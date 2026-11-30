import {api} from './api.js';
import {icon} from './icons.js';
import {drawing} from './plan.js';

const $ = id => document.getElementById(id);
document.querySelectorAll('[data-icon]').forEach(el => { el.innerHTML = icon(el.dataset.icon); });
const role = document.body.dataset.portal;
const manager = role === 'manager';
const destination = manager ? '/admin/' + location.hash : '/resident/';
if (manager) {
  $('preview').innerHTML = '<div class="shift-key"><strong>房态图例</strong><dl>' +
    '<dt><i class="lamp normal"></i>正常</dt><dd>当前无需维修</dd>' +
    '<dt><i class="lamp repair"></i>有报修</dt><dd>有维修待跟进</dd>' +
    '<dt><i class="lamp urgent"></i>紧急</dt><dd>有险情待处置</dd></dl></div>';
} else {
  $('preview').innerHTML = drawing;
}

function feedback(message, retry = false) {
  $('login-error').textContent = message;
  $('login-error').hidden = !message;
  $('retry-login').hidden = !retry;
}

async function prepare() {
  $('login-submit').disabled = true;
  $('retry-login').disabled = true;
  feedback('');
  try {
    const {user} = await api('auth/session');
    if (user?.role === role) {
      location.replace(destination);
      return;
    }
    if (!manager) {
      const {rooms} = await api('auth/rooms');
      $('room').replaceChildren(new Option('请选择房间', ''));
      for (const room of rooms) $('room').add(new Option(room, room));
      $('room').disabled = !rooms.length;
      if (!rooms.length) throw new Error('当前没有可登录的房间，请联系公寓管理员。');
    }
    $('login-submit').disabled = false;
  } catch (error) {
    feedback(error.message, true);
  } finally {
    $('retry-login').disabled = false;
  }
}

if (role) {
  $('retry-login').addEventListener('click', prepare);
  $('login-form').addEventListener('submit', async event => {
    event.preventDefault();
    if ($('login-submit').disabled) return;
    $('login-submit').disabled = true;
    feedback('');
    try {
      const credentials = manager ? {username: $('username').value.trim()} : {room: $('room').value};
      const {user} = await api('auth/login', {role, ...credentials, password: $('password').value});
      if (user?.role !== role) throw new Error('未能核实登录身份，请重试。');
      location.replace(destination);
    } catch (error) {
      feedback(error.message);
      $('login-submit').disabled = false;
      $('password').focus();
      $('password').select();
    }
  });
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
  void prepare();
}
