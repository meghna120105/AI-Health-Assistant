# Aarogya AI

Aarogya AI is a local health-information helper. It can answer general questions
using local health fact sheets and explain text-based PDF reports in everyday
words. It does not diagnose, and it is not a substitute for medical care.

## Windows setup

The project uses Python 3.11 or newer. In PowerShell, from the project folder:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --host 127.0.0.1
```

Activation is optional; the commands above call the virtual-environment Python
directly and do not require changing PowerShell's execution policy. Open
<http://127.0.0.1:8000>. The API documentation is at
<http://127.0.0.1:8000/docs>.

## Local accounts

People can create an account with an email address and a password of at least
12 characters, then sign in, change their password, or sign out. Accounts and
sessions are stored in the local SQLite file named by `AUTH_DB_PATH`
(`auth.db` by default); passwords are salted and hashed. Session cookies are
HTTP-only, and state-changing requests require a CSRF token.

This version is for use on this computer only. The default server listens on
`127.0.0.1`; do not expose it to a private network or the public internet as-is.
Email addresses are not verified, and there is no email password-reset service.
If someone forgets their password, they cannot recover the account through the
app.

Chat history and uploaded reports are not stored in the account database.
Uploaded report text is still sent to OpenRouter for processing as described
below. The local database contains account emails, password hashes, and active
session records; `.gitignore` excludes it from Git.

## OpenRouter configuration

The app reads `.env` from the project folder. Keep your key there and never
commit or share that file. It is ignored by Git. If `.env` does not exist, copy
the template without overwriting an existing key:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

To enter a key locally without displaying it in the terminal, use:

```powershell
$secureKey = Read-Host "OpenRouter API key" -AsSecureString
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
try {
    $plainKey = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    (Get-Content .env) `
        -replace '^OPENROUTER_API_KEY=.*$', "OPENROUTER_API_KEY=$plainKey" |
        Set-Content .env -Encoding ascii
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    Remove-Variable plainKey, secureKey -ErrorAction SilentlyContinue
}
```

The default chat and embedding models are listed in `.env.example`. Set
`CHAT_MODEL` and `EMBEDDING_MODEL` to models available to your OpenRouter
account. The app uses OpenRouter for both answers and embeddings. If the key or
either model is missing, `/api/health` reports what needs setup and chat/upload
requests return a clear configuration error. OpenRouter may charge for use and
has model-specific limits; check your account before choosing models.

## Search backend on Windows

The default `RAG_BACKEND=local` stores fact-sheet embeddings in an ignored local
JSON index and ranks passages with cosine similarity in Python. It does not
load Chroma or its gRPC DLL; embeddings still come from OpenRouter.

An initial Chroma import in this Windows environment was blocked by Windows
Application Control, so the app does not depend on it by default. A later safe
check succeeded: Chroma imported and indexed/retrieved synthetic text in a
disposable local database. No security setting was changed. Chroma remains an
optional backend; install it with
`.\.venv\Scripts\python.exe -m pip install -r requirements-chroma.txt`, then
set `RAG_BACKEND=chroma` in `.env`. If it is blocked or otherwise fails to
initialize, the app logs the issue and uses the local index instead.

## Reports, privacy, and safety

- The backend reads PDFs in memory and does not save uploaded files. Password
  protected, damaged, empty, oversized, and image-only/scanned PDFs are rejected
  with an explanation. OCR is not configured.
- **Report text is sent to OpenRouter** for extraction and explanation. Up to
  24,000 characters of extracted text are included. Only upload a report you
  are comfortable sharing with that service; review OpenRouter's current data
  handling terms for your account.
- General health answers use only retrieved local fact-sheet passages and show
  their source links. The assistant must not diagnose, invent citations or
  reference ranges, or recommend changing treatment.
- Every answer includes a medical disclaimer. For urgent symptoms, contact
  local emergency services.
- Any sample dashboard readings are labelled as examples, not real patient
  data. The local email account is not a medical profile, and consultations
  are not saved.

## Checks

Run the local tests without uploading a real medical record or calling
OpenRouter:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Check setup without revealing the key:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/health
```
