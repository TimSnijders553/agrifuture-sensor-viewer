'use strict';

// Also covers the existing sensor controls, which use fetch directly.
const originalFetch = window.fetch.bind(window);
window.fetch = async (url, options = {}) => {
  const headers = new Headers(options.headers);
  headers.set('X-Requested-With', 'SensorViewer');
  const response = await originalFetch(url, {...options, headers});
  if (response.status === 401 && document.body.dataset.accountPage !== 'login') {
    window.location.replace('/login.html');
  }
  return response;
};

(() => {
  const $ = id => document.getElementById(id);
  const translate = text => typeof t === 'function' ? t(text) : text;
  let lastMessage = '';
  const message = text => {
    lastMessage = text;
    if ($('account-message')) $('account-message').textContent = translate(text);
  };
  function label(id, text) {
    $(id).dataset.i18n = text;
    $(id).textContent = translate(text);
  }
  document.addEventListener('sensor-language-change', () => message(lastMessage));
  async function api(path, payload) {
    const response = await fetch(path, payload === undefined ? {} : {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || result.message || 'Please try again.');
    return result;
  }
  async function submit(form, work) {
    const button = form.querySelector('[type="submit"]');
    button.disabled = true;
    message('');
    try { await work(); } catch (error) { message(error.message); }
    finally { button.disabled = false; }
  }
  async function fillSchools(select) {
    const result = await api('/api/schools');
    select.replaceChildren(...result.schools.map(school => new Option(school.name, school.id)));
  }
  async function loginPage() {
    const status = await api('/api/auth/status');
    const form = $('login-form');
    let choices = [];
    const OTHER = '__other__';
    const picker = $('login-account');
    const typed = form.elements.username;
    // Shown when "Other account" is chosen (administrators are not listed), or when no list loads.
    function showTyped(visible) {
      $('username-field').hidden = !visible;
      typed.required = visible;
      if (visible) typed.focus();
    }
    function renderChoices() {
      const chosen = picker.value;
      const placeholder = new Option(translate('Choose your school'), '');
      placeholder.disabled = true;
      // One plain line per school. Only a school with several accounts also shows the username.
      const perSchool = new Map();
      for (const account of choices) perSchool.set(account.school, (perSchool.get(account.school) || 0) + 1);
      const options = choices
        .map(account => new Option(perSchool.get(account.school) > 1 ? `${account.school} (${account.username})` : account.school,
          account.username))
        .sort((a, b) => a.text.localeCompare(b.text));
      picker.replaceChildren(placeholder, ...options, new Option(translate('Other user…'), OTHER));
      let remembered = '';
      try { remembered = localStorage.getItem('sensor-viewer-account') || ''; } catch {}
      const keep = [chosen, remembered].find(value => value && [...picker.options].some(option => option.value === value));
      picker.value = keep || '';
      typed.value = picker.value === OTHER ? typed.value : picker.value;
    }
    picker.addEventListener('change', () => {
      typed.value = picker.value === OTHER ? '' : picker.value;
      showTyped(picker.value === OTHER);
      if (picker.value !== OTHER) form.elements.password.focus();
    });
    async function loadChoices() {
      try {
        const result = await api('/api/auth/usernames');
        choices = result.accounts;
      } catch {
        message('Account list unavailable. You can still type your username.');
        return;
      }
      if (!choices.length) return;  // Only an admin so far: keep the plain username field.
      renderChoices();
      $('account-choice').hidden = false;
      $('username-help').hidden = false;
      picker.required = true;
      showTyped(picker.value === OTHER);
    }
    document.addEventListener('sensor-language-change', renderChoices);
    if (status.setup_required) {
      label('auth-title', 'Create your admin account');
      label('auth-help', 'Choose your username, school, and a password of 10 to 128 characters. You can add other accounts after signing in.');
      label('login-submit', 'Create admin account');
      $('setup-school').hidden = false;
      form.elements.password.minLength = 10;
      form.elements.password.autocomplete = 'new-password';
      await fillSchools(form.elements.school_id);
    }
    $('login-submit').disabled = false;
    form.addEventListener('submit', event => {
      event.preventDefault();
      submit(form, async () => {
        const payload = Object.fromEntries(new FormData(form));
        payload.school_id = Number(payload.school_id);
        if (status.setup_required) {
          await api('/api/auth/setup', payload);
          // Setup succeeded even if the subsequent login temporarily fails.
          status.setup_required = false;
          label('auth-title', 'Sign in');
          label('auth-help', 'Use your account to open the sensor viewer.');
          label('login-submit', 'Sign in');
          $('setup-school').hidden = true;
          loadChoices();
        }
        await api('/api/auth/login', payload);
        // Remember the chosen account on this computer for the next sign-in.
        try { if (picker.value && picker.value !== OTHER) localStorage.setItem('sensor-viewer-account', picker.value); } catch {}
        window.location.replace('/');
      });
    });
    if (!status.setup_required) loadChoices();
  }
  async function adminPage() {
    const me = await api('/api/auth/me');
    if (!me.user) { window.location.replace('/login.html'); return; }
    if (me.user.role !== 'admin') { window.location.replace('/'); return; }
    const creating = document.body.dataset.accountPage === 'create';
    const form = $('account-form');
    await fillSchools(form.elements.school_id);
    function reset() {
      form.reset();
      form.elements.id.value = '';
      form.elements.password.required = true;
      label('edit-title', creating ? 'Account details' : 'Edit account');
      if (!creating) {
        $('account-editor').hidden = true;
        $('account-list-section').hidden = false;
      }
      label('password-hint', 'Use 10 to 128 characters.');
    }
    async function load() {
      if (creating) return;
      const result = await api('/api/accounts');
      $('accounts-list').replaceChildren(...result.accounts.map(account => {
        const row = document.createElement('tr');
        for (const key of ['id', 'username', 'school', 'school_id', 'role']) {
          const cell = document.createElement('td');
          if (key === 'role') cell.dataset.i18n = account[key];
          cell.textContent = key === 'role' ? translate(account[key]) : account[key];
          row.append(cell);
        }
        const passwordCell = document.createElement('td');
        if (result.passwordsViewable === false) {
          passwordCell.dataset.i18n = 'Not shown on the online server.';
          passwordCell.textContent = translate(passwordCell.dataset.i18n);
        } else if (account.password === null) {
          passwordCell.dataset.i18n = 'Set a new password to make it viewable.';
          passwordCell.textContent = translate(passwordCell.dataset.i18n);
        } else {
          const value = document.createElement('span');
          value.textContent = '••••••••';
          const reveal = document.createElement('button');
          reveal.type = 'button';
          let shown = false;
          const update = () => {
            value.textContent = shown ? account.password : '••••••••';
            reveal.dataset.i18n = shown ? 'Hide' : 'Show';
            reveal.textContent = translate(reveal.dataset.i18n);
            reveal.setAttribute('aria-expanded', String(shown));
          };
          reveal.addEventListener('click', () => { shown = !shown; update(); });
          update();
          passwordCell.append(value, ' ', reveal);
        }
        row.append(passwordCell);
        const cell = document.createElement('td');
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.i18n = 'Edit';
        button.textContent = translate('Edit');
        button.addEventListener('click', () => {
          $('account-editor').hidden = false;
          $('account-list-section').hidden = true;
          for (const key of ['id', 'username', 'school_id', 'role']) form.elements[key].value = account[key];
          form.elements.password.value = '';
          form.elements.password.required = false;
          label('edit-title', 'Edit account');
          label('password-hint', 'Leave the password empty to keep it, or enter a new one to reset it.');
          form.elements.username.focus();
        });
        cell.append(button);
        row.append(cell);
        return row;
      }));
    }
    $('cancel-edit')?.addEventListener('click', reset);
    form.addEventListener('submit', event => {
      event.preventDefault();
      submit(form, async () => {
        const payload = Object.fromEntries(new FormData(form));
        payload.school_id = Number(payload.school_id);
        const editing = !!payload.id;
        if (!creating && !editing) throw new Error('Choose an account to edit.');
        if (editing) payload.id = Number(payload.id); else delete payload.id;
        await api(editing ? '/api/accounts/update' : '/api/accounts/create', payload);
        reset();
        // Resetting your own password ends your existing sessions.
        const me = await api('/api/auth/me');
        if (!me.user) { window.location.replace('/login.html'); return; }
        if (me.user.role !== 'admin') { window.location.replace('/'); return; }
        await load();
        message('Account saved.');
      });
    });
    await load();
  }
  async function sensorPage() {
    const result = await api('/api/auth/me');
    if (!result.user) { window.location.replace('/login.html'); return; }
    const user = result.user;
    setLanguageRole(user.role);
    $('dev-mode-button').hidden = user.role !== 'admin';
    const showAccount = () => {
      $('signed-in-user').textContent = `${user.username} · ${translate(user.role)}`;
    };
    showAccount();
    document.addEventListener('sensor-language-change', showAccount);
    $('manage-accounts').hidden = user.role !== 'admin';
    if ($('create-account')) $('create-account').hidden = user.role !== 'admin';
    $('sign-out').addEventListener('click', async () => {
      try { await api('/api/auth/logout', {}); window.location.replace('/login.html'); }
      catch (error) { message(error.message); }
    });
  }
  const page = document.body.dataset.accountPage;
  (page === 'login' ? loginPage() : page === 'admin' || page === 'create' ? adminPage() : sensorPage())
    .catch(error => message(error.message));
})();
