const toast = document.getElementById('toast');
const connectionStatus = document.getElementById('connectionStatus');
const conversation = document.querySelector('.conversation');
const sourceLibrary = document.getElementById('sourceLibrary');
const sourceList = document.getElementById('sourceList');
let toastTimer;
let csrfToken = '';
const API = '';
const DISCLAIMER = 'For information only, not a diagnosis. Please consult a qualified doctor.';

function showToast(message) {
  toast.textContent = message;
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 4200);
}

function setConnectionStatus(message, isError = false) {
  connectionStatus.textContent = message;
  connectionStatus.classList.toggle('error', isError);
  connectionStatus.hidden = !message;
}

async function loadHealthStatus() {
  try {
    const response = await fetch(`${API}/api/health`);
    if (!response.ok) throw new Error('Health check failed');
    const health = await response.json();
    if (!health.configured) {
      setConnectionStatus((health.setup_errors || []).join(' '), true);
      return;
    }
    const backend = health.rag_backend === 'local' ? 'local search' : 'Chroma';
    setConnectionStatus(`Ready to connect to OpenRouter · ${backend} enabled.`);
  } catch {
    setConnectionStatus('Could not reach the backend. Start it with the PowerShell commands in README.md.', true);
  }
}

function showAuth(mode = 'login') {
  csrfToken = '';
  document.getElementById('loginPassword').value = '';
  document.getElementById('registerPassword').value = '';
  document.getElementById('registerPasswordConfirm').value = '';
  document.getElementById('changePasswordForm').reset();
  document.getElementById('appShell').hidden = true;
  document.getElementById('authScreen').hidden = false;
  document.getElementById('accountModal').hidden = true;
  document.getElementById('accountModal').classList.remove('open');
  document.getElementById('accountModal').setAttribute('aria-hidden', 'true');
  document.getElementById('authError').hidden = true;
  document.getElementById('authError').textContent = '';
  const registering = mode === 'register';
  document.getElementById('loginForm').hidden = registering;
  document.getElementById('registerForm').hidden = !registering;
  document.getElementById('loginTab').classList.toggle('active', !registering);
  document.getElementById('registerTab').classList.toggle('active', registering);
  document.getElementById('loginTab').setAttribute('aria-selected', String(!registering));
  document.getElementById('registerTab').setAttribute('aria-selected', String(registering));
  document.getElementById('authTitle').textContent = registering ? 'Create your account' : 'Welcome back';
  document.querySelector('.auth-intro').textContent = registering
    ? 'Create an account on this computer.'
    : 'Sign in to your local Aarogya account.';
}

function showApp(user) {
  document.getElementById('authScreen').hidden = true;
  document.getElementById('appShell').hidden = false;
  const email = user.email || '';
  document.getElementById('profileEmail').textContent = email;
  document.getElementById('profileAvatar').textContent = email.charAt(0).toUpperCase() || 'A';
  document.getElementById('accountEmail').textContent = email;
}

function showAuthError(message) {
  const error = document.getElementById('authError');
  error.textContent = message;
  error.hidden = false;
}

function responseMessage(body, fallback) {
  return typeof body.detail === 'string' ? body.detail : fallback;
}

async function submitAuthRequest(path, payload, form) {
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  document.getElementById('authError').hidden = true;
  try {
    const response = await fetch(`${API}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const body = await response.json();
    if (!response.ok) {
      showAuthError(responseMessage(body, 'Could not sign in. Please check the details and try again.'));
      return;
    }
    csrfToken = body.csrf_token;
    form.reset();
    showApp(body.user);
    await loadHealthStatus();
  } catch {
    showAuthError('Could not reach the local app. Start the server and try again.');
  } finally {
    button.disabled = false;
  }
}

async function initializeAuthentication() {
  try {
    const response = await fetch(`${API}/api/auth/session`);
    if (!response.ok) throw new Error('Session check failed');
    const session = await response.json();
    if (session.authenticated) {
      csrfToken = session.csrf_token;
      showApp(session.user);
      await loadHealthStatus();
    } else {
      showAuth();
    }
  } catch {
    showAuth();
    showAuthError('Could not reach the local app. Start the server and refresh this page.');
  }
}

document.getElementById('loginTab').addEventListener('click', () => showAuth('login'));
document.getElementById('registerTab').addEventListener('click', () => showAuth('register'));

document.getElementById('loginForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  await submitAuthRequest('/api/auth/login', {
    email: document.getElementById('loginEmail').value,
    password: document.getElementById('loginPassword').value,
  }, form);
});

document.getElementById('registerForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const password = document.getElementById('registerPassword').value;
  if (password !== document.getElementById('registerPasswordConfirm').value) {
    showAuthError('The passwords do not match.');
    return;
  }
  await submitAuthRequest('/api/auth/register', {
    email: document.getElementById('registerEmail').value,
    password,
  }, form);
});

function showSection(section) {
  const title = document.getElementById('pageTitle');
  sourceLibrary.hidden = true;
  conversation.hidden = false;
  document.querySelector('.composer-area').hidden = false;
  if (section === 'Assistant') {
    title.textContent = 'How can I help with your health today?';
  } else if (section === 'Medical reports') {
    title.textContent = 'Explain a PDF report';
    document.getElementById('reportFile').click();
  } else if (section === 'Health trends') {
    title.textContent = 'Example health readings';
    showToast('Dashboard readings are examples only, not real patient data.');
    document.querySelector('.trend-card').scrollIntoView({ behavior: 'smooth', block: 'center' });
  }
}

document.querySelectorAll('.nav-item').forEach((item) => item.addEventListener('click', async () => {
  document.querySelector('.nav-item.active')?.classList.remove('active');
  item.classList.add('active');
  const section = item.dataset.section;
  document.querySelector('.sidebar').classList.remove('open');
  if (section === 'Knowledge base') {
    document.getElementById('pageTitle').textContent = 'Health fact sheets';
    conversation.hidden = true;
    document.querySelector('.composer-area').hidden = true;
    sourceLibrary.hidden = false;
    await loadSources();
  } else {
    showSection(section);
  }
}));

document.getElementById('newChat').addEventListener('click', () => {
  conversation.querySelectorAll('.user-message, .answer-card:not(#welcomeCard)').forEach((node) => node.remove());
  document.getElementById('welcomeCard').hidden = false;
  document.getElementById('chatInput').value = '';
  sourceLibrary.hidden = true;
  conversation.hidden = false;
  document.querySelector('.composer-area').hidden = false;
  document.getElementById('pageTitle').textContent = 'How can I help with your health today?';
  document.querySelector('.nav-item.active')?.classList.remove('active');
  document.querySelector('.nav-item[data-section="Assistant"]').classList.add('active');
  document.getElementById('chatInput').focus();
  showToast('New consultation started. Nothing from this session is saved.');
  document.querySelector('.sidebar').classList.remove('open');
});

document.querySelectorAll('.quick-replies button').forEach((button) => button.addEventListener('click', () => {
  const input = document.getElementById('chatInput');
  input.value = button.childNodes[0].textContent.trim();
  input.focus();
}));

function appendAnswer(question, data) {
  document.getElementById('welcomeCard').hidden = true;

  const user = document.createElement('div');
  user.className = 'user-message';
  const avatar = document.createElement('span');
  avatar.className = 'message-avatar';
  avatar.textContent = 'Y';
  const bubble = document.createElement('div');
  bubble.className = 'user-bubble';
  const questionText = document.createElement('p');
  questionText.textContent = question;
  bubble.append(questionText);
  user.append(avatar, bubble);

  const card = document.createElement('article');
  card.className = 'answer-card';
  const top = document.createElement('div');
  top.className = 'answer-top';
  const mark = document.createElement('div');
  mark.className = 'assistant-mark';
  mark.textContent = '✳';
  const identity = document.createElement('div');
  const name = document.createElement('div');
  name.className = 'assistant-name';
  name.textContent = 'Aarogya · AI HEALTH ASSISTANT';
  const title = document.createElement('div');
  title.className = 'answer-title';
  title.textContent = 'A clear answer';
  identity.append(name, title);
  top.append(mark, identity);
  const paragraph = document.createElement('p');
  paragraph.className = 'summary';
  let answerText = data.answer || 'I could not prepare an answer.';
  if (answerText.toLowerCase().endsWith(DISCLAIMER.toLowerCase())) {
    answerText = answerText.slice(0, -DISCLAIMER.length).trimEnd();
  }
  paragraph.textContent = answerText;
  card.append(top, paragraph);

  if (data.lab_values?.length) {
    const extracted = document.createElement('section');
    extracted.className = 'extracted-values';
    const heading = document.createElement('h3');
    heading.textContent = 'AI-extracted text · please verify against your report';
    const list = document.createElement('ul');
    data.lab_values.forEach((value) => {
      const item = document.createElement('li');
      const details = [value.name, value.value, value.unit, value.reference_range]
        .filter((part) => part !== undefined && part !== '')
        .join(' · ');
      item.textContent = details || 'Unclear result';
      list.append(item);
    });
    extracted.append(heading, list);
    card.append(extracted);
  }

  if (data.citations?.length) {
    const sources = document.createElement('div');
    sources.className = 'sources';
    const label = document.createElement('span');
    label.className = 'section-label';
    label.textContent = 'FACT SHEET SOURCES';
    sources.append(label);
    data.citations.forEach((citation, index) => {
      const link = document.createElement('a');
      link.className = 'source-pill';
      link.textContent = `[${index + 1}] ${citation.title || citation.source || 'Health source'}`;
      if (/^https?:\/\//i.test(citation.url || '')) {
        link.href = citation.url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
      } else {
        link.removeAttribute('href');
      }
      sources.append(link);
    });
    card.append(sources);
  }

  const disclaimer = document.createElement('div');
  disclaimer.className = 'disclaimer';
  disclaimer.textContent = `ⓘ ${data.disclaimer || DISCLAIMER}`;
  card.append(disclaimer);
  conversation.append(user, card);
  card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });

  const steps = document.querySelector('.reasoning-list');
  steps.replaceChildren();
  (data.steps || []).forEach((step) => {
    const row = document.createElement('div');
    row.className = 'reason-step';
    const check = document.createElement('span');
    check.className = 'step-check';
    check.textContent = '✓';
    row.append(check, document.createTextNode(step));
    steps.append(row);
  });
  const strength = document.querySelector('.strength-row strong');
  if (strength) strength.textContent = data.evidence_strength || 'Limited';
  const strengthBar = document.querySelector('.strength-track span');
  if (strengthBar) strengthBar.style.width = data.citations?.length ? '70%' : '12%';
  const strengthNote = document.querySelector('.strength-note');
  if (strengthNote) {
    strengthNote.textContent = data.citations?.length
      ? 'Fact-sheet sources were retrieved; this is not a measure of certainty.'
      : 'No supporting fact-sheet passages were found.';
  }
}

async function showApiError(response) {
  let message = 'The request could not be completed. Check the backend setup.';
  try {
    const body = await response.json();
    if (typeof body.detail === 'string') message = body.detail;
  } catch {
    message = 'The request failed. Check that the backend is running and configured.';
  }
  if (response.status === 401) {
    csrfToken = '';
    showAuth();
    showAuthError(message);
  }
  setConnectionStatus(message, true);
  showToast(message);
  return message;
}

document.getElementById('chatForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const input = document.getElementById('chatInput');
  const question = input.value.trim();
  if (!question) {
    showToast('Type a health question to get started.');
    input.focus();
    return;
  }
  const send = document.querySelector('.send-button');
  send.disabled = true;
  send.textContent = 'Thinking…';
  input.disabled = true;
  try {
    const response = await fetch(`${API}/api/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
      body: JSON.stringify({ question }),
    });
    if (!response.ok) {
      await showApiError(response);
      return;
    }
    appendAnswer(question, await response.json());
    input.value = '';
    setConnectionStatus('');
  } catch {
    showToast('Could not reach the assistant. Start it at http://127.0.0.1:8000.');
  } finally {
    send.disabled = false;
    send.innerHTML = 'Send <span>↑</span>';
    input.disabled = false;
    input.focus();
  }
});

document.querySelector('.attach-button').addEventListener('click', () => {
  document.getElementById('reportFile').click();
});

document.getElementById('reportFile').addEventListener('change', async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  const confirmed = window.confirm(
    'Aarogya AI reads the PDF in memory and sends up to 24,000 characters of extracted report text to OpenRouter for processing. The uploaded file is not saved by this app. Continue only if you are comfortable sharing this report.'
  );
  if (!confirmed) {
    event.target.value = '';
    return;
  }
  const form = new FormData();
  form.append('file', file);
  form.append(
    'question',
    'Please explain the printed information in this report in everyday words. Do not diagnose.',
  );
  showToast('Reading the PDF. Its text will be sent to OpenRouter.');
  const attach = document.querySelector('.attach-button');
  attach.disabled = true;
  try {
    const response = await fetch(`${API}/api/reports/analyze`, {
      method: 'POST',
      headers: { 'X-CSRF-Token': csrfToken },
      body: form,
    });
    if (!response.ok) {
      await showApiError(response);
      return;
    }
    appendAnswer(`Uploaded PDF: ${file.name}`, await response.json());
    setConnectionStatus('');
    showToast('Report explanation is ready. Verify extracted details against the PDF.');
  } catch {
    showToast('Could not reach the assistant. Start it at http://127.0.0.1:8000.');
  } finally {
    event.target.value = '';
    attach.disabled = false;
  }
});

async function loadSources() {
  sourceList.replaceChildren();
  const loading = document.createElement('p');
  loading.textContent = 'Loading fact-sheet sources…';
  sourceList.append(loading);
  try {
    const response = await fetch(`${API}/api/sources`);
    if (!response.ok) {
      sourceList.textContent = await showApiError(response);
      return;
    }
    const data = await response.json();
    sourceList.replaceChildren();
    if (!data.sources?.length) {
      sourceList.textContent = 'No fact sheets are available.';
      return;
    }
    data.sources.forEach((source) => {
      const item = document.createElement('article');
      item.className = 'source-item';
      const title = document.createElement('strong');
      title.textContent = source.title;
      const publisher = document.createElement('p');
      publisher.textContent = source.source;
      item.append(title, publisher);
      if (/^https?:\/\//i.test(source.url || '')) {
        const link = document.createElement('a');
        link.href = source.url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.textContent = 'Open original fact sheet';
        item.append(link);
      }
      sourceList.append(item);
    });
  } catch {
    sourceList.textContent = 'Could not load fact-sheet sources. Check the backend.';
  }
}

document.querySelectorAll('.answer-actions button').forEach((button) => button.addEventListener('click', async () => {
  const action = button.textContent.trim().toLowerCase();
  if (action.includes('copy')) {
    try {
      await navigator.clipboard.writeText(document.querySelector('.answer-card').innerText);
      showToast('Answer copied to clipboard.');
    } catch {
      showToast('Clipboard access is unavailable.');
    }
  } else {
    showToast(action.includes('helpful') ? 'Thanks for your feedback.' : 'Sharing is not available in this local app.');
  }
}));

const accountModal = document.getElementById('accountModal');

function openAccountSettings() {
  document.getElementById('accountMessage').textContent = '';
  accountModal.hidden = false;
  accountModal.classList.add('open');
  accountModal.setAttribute('aria-hidden', 'false');
  document.getElementById('currentPassword').focus();
}

function closeAccountSettings() {
  accountModal.classList.remove('open');
  accountModal.setAttribute('aria-hidden', 'true');
  accountModal.hidden = true;
  document.getElementById('changePasswordForm').reset();
  document.getElementById('accountMessage').textContent = '';
}

document.getElementById('accountButton').addEventListener('click', openAccountSettings);
document.getElementById('accountClose').addEventListener('click', closeAccountSettings);
document.querySelector('.account-backdrop').addEventListener('click', closeAccountSettings);

document.getElementById('changePasswordForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const newPassword = document.getElementById('newPassword').value;
  if (newPassword !== document.getElementById('confirmNewPassword').value) {
    document.getElementById('accountMessage').textContent = 'The new passwords do not match.';
    return;
  }
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  document.getElementById('accountMessage').textContent = '';
  try {
    const response = await fetch(`${API}/api/auth/password`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
      body: JSON.stringify({
        current_password: document.getElementById('currentPassword').value,
        new_password: newPassword,
      }),
    });
    const body = await response.json();
    if (!response.ok) {
      const message = responseMessage(body, 'Could not change the password.');
      if (response.status === 401 && /session has expired/i.test(message)) {
        showAuth();
        showAuthError(message);
      } else {
        document.getElementById('accountMessage').textContent = message;
      }
      return;
    }
    csrfToken = body.csrf_token;
    showApp(body.user);
    form.reset();
    document.getElementById('accountMessage').textContent = 'Password updated.';
    showToast('Password updated. Other active sessions were signed out.');
  } catch {
    document.getElementById('accountMessage').textContent = 'Could not reach the local app.';
  } finally {
    button.disabled = false;
  }
});

document.getElementById('logoutButton').addEventListener('click', async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const response = await fetch(`${API}/api/auth/logout`, {
      method: 'POST',
      headers: { 'X-CSRF-Token': csrfToken },
    });
    if (!response.ok) {
      await showApiError(response);
      return;
    }
    csrfToken = '';
    document.getElementById('changePasswordForm').reset();
    document.getElementById('loginForm').reset();
    closeAccountSettings();
    showAuth('login');
  } catch {
    document.getElementById('accountMessage').textContent = 'Could not reach the local app.';
  } finally {
    button.disabled = false;
  }
});

const modal = document.getElementById('modal');
function closeModal() {
  modal.classList.remove('open');
  modal.setAttribute('aria-hidden', 'true');
}
document.getElementById('emergencyButton').addEventListener('click', () => {
  modal.classList.add('open');
  modal.setAttribute('aria-hidden', 'false');
  document.getElementById('modalDone').focus();
});
document.querySelector('.modal-close').addEventListener('click', closeModal);
document.getElementById('modalDone').addEventListener('click', closeModal);
document.querySelector('.modal-backdrop').addEventListener('click', closeModal);
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    closeModal();
    closeAccountSettings();
  }
});
document.getElementById('menuToggle').addEventListener('click', () => {
  document.querySelector('.sidebar').classList.toggle('open');
});

document.querySelector('.share-button').addEventListener('click', async () => {
  const answer = [...conversation.querySelectorAll('.answer-card:not(#welcomeCard)')].pop();
  if (!answer) {
    showToast('There is no answer to share yet.');
    return;
  }
  try {
    await navigator.clipboard.writeText(answer.innerText);
    showToast('Latest answer copied to clipboard.');
  } catch {
    showToast('Clipboard access is unavailable.');
  }
});

initializeAuthentication();
