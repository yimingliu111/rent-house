const role = document.body.dataset.portal;
let identity = null;

export function bindIdentity(user) {
  identity = user;
}

function leaveWorkspace(url) {
  const content = document.getElementById('workspace');
  if (content) content.hidden = true;
  document.getElementById('detail')?.close();
  location.replace(url);
}

export async function verifyIdentity() {
  if (!identity) return;
  const {user} = await api('auth/session');
  if (!user || user.role !== identity.role) {
    leaveWorkspace(role === 'manager' ? '/admin/login/' : '/resident/login/');
  } else if (user.room !== identity.room) {
    leaveWorkspace(role === 'manager' ? '/admin/' : '/resident/');
  }
}

export async function api(path, payload) {
  const url = new URL('/api/' + path, location.origin);
  if (identity && (!path.startsWith('auth/') || path === 'auth/logout')) {
    url.searchParams.set('role', identity.role);
    if (identity.room) url.searchParams.set('room', identity.room);
  }
  const headers = {};
  if (role) headers['X-Repair-Portal'] = role;
  if (payload !== undefined) headers['Content-Type'] = 'application/json';
  let response;
  try {
    response = await fetch(url, {
      method: payload === undefined ? 'GET' : 'POST',
      headers, credentials: 'same-origin',
      body: payload === undefined ? undefined : JSON.stringify(payload), cache: 'no-store'
    });
  } catch {
    throw new Error('连接失败，请检查本地服务后重试。');
  }
  let data;
  try { data = await response.json(); }
  catch { throw new Error('服务暂时无法响应，请确认后端已启动。'); }
  if (!response.ok || data.ok === false) {
    if (response.status === 401 && identity) {
      leaveWorkspace(role === 'manager' ? '/admin/login/' : '/resident/login/');
    }
    if (response.status === 403 && identity && path !== 'auth/session') await verifyIdentity();
    const error = new Error(data.error || data.message || '操作未完成，请刷新后重试。');
    error.status = response.status;
    throw error;
  }
  return data;
}

export function escapeText(value) {
  return String(value ?? '').replace(/[&<>"']/g, c =>
    ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}
