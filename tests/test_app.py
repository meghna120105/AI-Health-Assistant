import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf
from fastapi.testclient import TestClient

from backend import main
from backend.pipeline import DISCLAIMER, HealthPipeline
from backend.rag import HealthKnowledgeBase
from backend.settings import Settings


class FakeEmbeddings:
    def __init__(self):
        self.calls = []
        self.embeddings = SimpleNamespace(create=self.create)

    def create(self, model, input):
        self.calls.append((model, input))
        data = []
        for text in input:
            vector = [1.0, 0.0] if "glucose" in text.lower() else [0.0, 1.0]
            data.append(SimpleNamespace(embedding=vector))
        return SimpleNamespace(data=data)


class FakeChat:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self.create)
        )

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=self.answer)
                )
            ]
        )


class FakeKnowledgeBase:
    def __init__(self):
        self.last_query = ""

    def retrieve(self, query, limit):
        self.last_query = query
        return [
            {
                "text": "A glucose result depends on the type of test.",
                "title": "Glucose tests",
                "source": "Public fact sheet",
                "url": "https://example.org/glucose",
            }
        ][:limit]


class StubPipeline:
    def __init__(self):
        self.calls = []

    async def run(self, question, report_text=""):
        self.calls.append((question, report_text))
        return {
            "answer": "Example answer.",
            "citations": [],
            "disclaimer": DISCLAIMER,
            "steps": ["Safety check passed"],
        }


class LocalSearchTests(unittest.TestCase):
    def test_local_index_ranks_fact_sheets_with_openrouter_embeddings(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            sheets = root / "sheets"
            sheets.mkdir()
            (sheets / "glucose.txt").write_text(
                "Title: Glucose tests\n"
                "Source: Public health source\n"
                "URL: https://example.org/glucose\n\n"
                "Glucose tests depend on fasting status.",
                encoding="utf-8",
            )
            (sheets / "vitamin.txt").write_text(
                "Title: Vitamin D\n"
                "Source: Public health source\n"
                "URL: https://example.org/vitamin-d\n\n"
                "Vitamin D supports bone health.",
                encoding="utf-8",
            )
            config = Settings(
                _env_file=None,
                fact_sheets_dir=str(sheets),
                local_index_path=str(root / "index.json"),
                embedding_model="test/embedding",
            )
            embedding_client = FakeEmbeddings()
            knowledge_base = HealthKnowledgeBase(config, embedding_client)

            results = knowledge_base.retrieve("glucose test")

            self.assertEqual(results[0]["title"], "Glucose tests")
            self.assertEqual(results[0]["url"], "https://example.org/glucose")
            self.assertTrue((root / "index.json").is_file())
            self.assertEqual(len(embedding_client.calls), 2)
            self.assertEqual(embedding_client.calls[0][0], "test/embedding")

    def test_emergency_response_skips_external_models_and_has_disclaimer(self):
        config = Settings(_env_file=None, chat_model="test/chat")
        pipeline = HealthPipeline(
            FakeChat("This must not be used."),
            config,
            object(),
        )

        result = asyncio.run(pipeline.run("I have severe chest pain"))

        self.assertIn("local emergency services", result["answer"])
        self.assertIn(DISCLAIMER, result["answer"])
        self.assertEqual(result["citations"], [])

    def test_answer_removes_citations_not_in_retrieved_sources(self):
        config = Settings(_env_file=None, chat_model="test/chat")
        fake_chat = FakeChat("The source says this [1]. Unsupported claim [9].")
        fake_knowledge_base = FakeKnowledgeBase()
        pipeline = HealthPipeline(fake_chat, config, fake_knowledge_base)

        result = asyncio.run(pipeline.run("What affects glucose tests?"))

        self.assertIn("[1]", result["answer"])
        self.assertNotIn("[9]", result["answer"])
        self.assertIn(DISCLAIMER, result["answer"])
        self.assertIn("glucose", fake_knowledge_base.last_query.lower())
        self.assertTrue(fake_chat.calls)


class ConfigurationTests(unittest.TestCase):
    def test_missing_key_and_models_are_reported_without_values(self):
        config = Settings(
            _env_file=None,
            openrouter_api_key="",
            chat_model="",
            embedding_model="",
        )

        problems = main.configuration_errors(config)

        self.assertTrue(any("OPENROUTER_API_KEY" in item for item in problems))
        self.assertTrue(any("CHAT_MODEL" in item for item in problems))
        self.assertTrue(any("EMBEDDING_MODEL" in item for item in problems))


class ApiFlowTests(unittest.TestCase):
    def setUp(self):
        self.password_iterations_patch = patch("backend.auth.PASSWORD_ITERATIONS", 1000)
        self.password_iterations_patch.start()
        self.temporary = tempfile.TemporaryDirectory()
        self.test_settings = main.settings.model_copy(
            update={"auth_db_path": str(Path(self.temporary.name) / "auth.db")}
        )
        self.settings_patch = patch("backend.main.settings", self.test_settings)
        self.settings_patch.start()
        self.context = TestClient(main.app)
        self.client = self.context.__enter__()
        self.original_pipeline = main.pipeline
        self.stub_pipeline = StubPipeline()
        main.pipeline = self.stub_pipeline
        response = self.client.post(
            "/api/auth/register",
            json={
                "email": "person@example.test",
                "password": "A long sample password 2026!",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.csrf_token = response.json()["csrf_token"]
        session_cookie = response.headers["set-cookie"].casefold()
        self.assertIn("httponly", session_cookie)
        self.assertIn("samesite=lax", session_cookie)

    def tearDown(self):
        main.pipeline = self.original_pipeline
        self.context.__exit__(None, None, None)
        self.settings_patch.stop()
        self.temporary.cleanup()
        self.password_iterations_patch.stop()

    @staticmethod
    def make_pdf(text=None):
        document = pymupdf.open()
        page = document.new_page()
        if text:
            page.insert_text((72, 72), text)
        data = document.tobytes()
        document.close()
        return data

    def test_chat_endpoint_runs_pipeline(self):
        response = self.client.post(
            "/api/chat",
            json={"question": "What does this fact sheet say?"},
            headers={"X-CSRF-Token": self.csrf_token},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.stub_pipeline.calls[0][0], "What does this fact sheet say?")

    def test_public_fact_sheet_sources_do_not_require_ai_setup(self):
        response = self.client.get("/api/sources")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["sources"]), 4)

    def test_chat_requires_a_session_and_csrf_token(self):
        self.client.cookies.clear()
        missing_session = self.client.post(
            "/api/chat", json={"question": "A general question"}
        )
        self.assertEqual(missing_session.status_code, 401)

        self.client.post(
            "/api/auth/login",
            json={
                "email": "person@example.test",
                "password": "A long sample password 2026!",
            },
        )
        missing_csrf = self.client.post(
            "/api/chat", json={"question": "A general question"}
        )
        self.assertEqual(missing_csrf.status_code, 403)

    def test_registration_rejects_duplicate_email_and_short_password(self):
        duplicate = self.client.post(
            "/api/auth/register",
            json={
                "email": "PERSON@example.test",
                "password": "Another long sample password!",
            },
        )
        short_password = self.client.post(
            "/api/auth/register",
            json={"email": "other@example.test", "password": "short"},
        )

        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(short_password.status_code, 422)

    def test_registration_rejects_cross_origin_requests(self):
        response = self.client.post(
            "/api/auth/register",
            headers={"Origin": "http://untrusted.example"},
            json={
                "email": "other@example.test",
                "password": "A long sample password 2026!",
            },
        )

        self.assertEqual(response.status_code, 403)

    def test_password_change_and_logout_revoke_the_session(self):
        response = self.client.post(
            "/api/auth/password",
            headers={"X-CSRF-Token": self.csrf_token},
            json={
                "current_password": "A long sample password 2026!",
                "new_password": "A different sample password 2026!",
            },
        )
        self.assertEqual(response.status_code, 200)
        new_csrf = response.json()["csrf_token"]

        old_password = self.client.post(
            "/api/auth/login",
            json={
                "email": "person@example.test",
                "password": "A long sample password 2026!",
            },
        )
        self.assertEqual(old_password.status_code, 401)

        logout = self.client.post(
            "/api/auth/logout", headers={"X-CSRF-Token": new_csrf}
        )
        self.assertEqual(logout.status_code, 200)
        self.assertFalse(self.client.get("/api/auth/session").json()["authenticated"])

    def test_chat_reports_missing_key_and_model_setup(self):
        incomplete = main.settings.model_copy(
            update={
                "openrouter_api_key": "",
                "chat_model": "",
                "embedding_model": "",
            }
        )
        previous_pipeline = main.pipeline
        main.pipeline = None
        try:
            with patch("backend.main.settings", incomplete):
                response = self.client.post(
                    "/api/chat",
                    json={"question": "Explain a health fact sheet"},
                    headers={"X-CSRF-Token": self.csrf_token},
                )
        finally:
            main.pipeline = previous_pipeline

        self.assertEqual(response.status_code, 503)
        detail = response.json()["detail"]
        self.assertIn("OPENROUTER_API_KEY", detail)
        self.assertIn("CHAT_MODEL", detail)
        self.assertIn("EMBEDDING_MODEL", detail)

    def test_pdf_text_is_extracted_and_sent_to_pipeline(self):
        response = self.client.post(
            "/api/reports/analyze",
            headers={"X-CSRF-Token": self.csrf_token},
            files={
                "file": (
                    "synthetic-example.pdf",
                    self.make_pdf("Synthetic example marker: DEMO-123."),
                    "application/pdf",
                )
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("DEMO-123", self.stub_pipeline.calls[0][1])

    def test_rejects_non_pdf_and_damaged_pdf(self):
        non_pdf = self.client.post(
            "/api/reports/analyze",
            headers={"X-CSRF-Token": self.csrf_token},
            files={"file": ("notes.txt", b"not a PDF", "text/plain")},
        )
        damaged_pdf = self.client.post(
            "/api/reports/analyze",
            headers={"X-CSRF-Token": self.csrf_token},
            files={"file": ("damaged.pdf", b"not a PDF", "application/pdf")},
        )

        self.assertEqual(non_pdf.status_code, 415)
        self.assertEqual(damaged_pdf.status_code, 400)
        self.assertIn("could not be read", damaged_pdf.json()["detail"])

    def test_rejects_empty_oversized_and_scanned_pdfs(self):
        empty = self.client.post(
            "/api/reports/analyze",
            headers={"X-CSRF-Token": self.csrf_token},
            files={"file": ("empty.pdf", b"", "application/pdf")},
        )
        oversized = self.client.post(
            "/api/reports/analyze",
            headers={"X-CSRF-Token": self.csrf_token},
            files={
                "file": (
                    "large.pdf",
                    b"x" * (main.settings.max_upload_mb * 1024 * 1024 + 1),
                    "application/pdf",
                )
            },
        )
        scanned = self.client.post(
            "/api/reports/analyze",
            headers={"X-CSRF-Token": self.csrf_token},
            files={
                "file": (
                    "image-only.pdf",
                    self.make_pdf(),
                    "application/pdf",
                )
            },
        )

        self.assertEqual(empty.status_code, 400)
        self.assertEqual(oversized.status_code, 413)
        self.assertEqual(scanned.status_code, 422)
        self.assertIn("scanned", scanned.json()["detail"])

    def test_chroma_import_failure_falls_back_to_local(self):
        chroma_settings = main.settings.model_copy(update={"rag_backend": "chroma"})
        original_knowledge_base = main.HealthKnowledgeBase

        def fail_for_chroma(config, embedding_client):
            if config.rag_backend == "chroma":
                raise RuntimeError("Simulated blocked Chroma dependency.")
            return original_knowledge_base(config, embedding_client)

        with patch("backend.main.settings", chroma_settings):
            with patch(
                "backend.main.HealthKnowledgeBase", side_effect=fail_for_chroma
            ):
                with TestClient(main.app) as client:
                    status = client.get("/api/health").json()

        self.assertEqual(status["rag_backend"], "local")
