import {api, escapeText as e} from '../api.js';
import {icon} from '../icons.js';
import {mountPlan} from '../plan.js';
import {renderTrace, turnReceipt} from '../trace.js';
import {renderIncidents, renderMine} from '../tickets.js';
import {ticketsForBucket} from '../handoff.js';
import {$, notice, workspace} from '../app.js';

const suggestions = [
  ['描述故障', ''], ['查询进度', '我想查一下我的工单进度。'],
  ['查询公共故障', '查一下本栋热水故障。']
];
const historyTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'
});
const state = {conversations: null, active: null, messages: null, expanded: false, location: '',
  sending: false, loading: false, managing: false, traceOpen: false, pending: null, retry: null};
const drafts = new Map();
const desk = workspace(renderDashboard);
const plan = mountPlan($('location-plan'), location => {
  chooseLocation(location);
  if (location) {
    showPlan(false);
    $('message').focus();
  }
});

function showPlan(visible) {
  $('plan-section').hidden = !visible;
  $('pick-place').setAttribute('aria-expanded', String(visible));
}
$('plan-close').addEventListener('click', () => {
  showPlan(false);
  $('pick-place').focus();
});

function chooseLocation(location) {
  state.location = location || '';
  plan.setLocation(state.location);
  $('chosen-place').textContent = state.location || '选报修位置';
  $('clear-place').hidden = !state.location;
}
$('pick-place').addEventListener('click', () => {
  if (!$('plan-section').hidden) {
    showPlan(false);
    return;
  }
  showPlan(true);
  const active = $('location-plan').querySelector('[aria-pressed="true"]') ||
      $('location-plan').querySelector('button[data-location]');
  active?.focus();
});
$('clear-place').addEventListener('click', () => {
  chooseLocation('');
  $('message').focus();
});

const lastTicketList = new Map();
function renderTicketList(id, tickets, emptyMessage) {
  const html = renderMine(tickets, emptyMessage);
  if (lastTicketList.get(id) !== html) {
    $(id).innerHTML = html;
    lastTicketList.set(id, html);
  }
}

function renderMyTickets(tickets) {
  const active = ticketsForBucket(tickets);
  const review = ticketsForBucket(tickets, 'confirm');
  const archived = ticketsForBucket(tickets, 'archived');
  $('ticket-count').textContent = active.length;
  if (active.length <= 3) state.expanded = false;
  renderTicketList('my-tickets', state.expanded ? active : active.slice(0, 3), '当前没有待处理的报修。');
  $('more-tickets').hidden = active.length <= 3;
  $('more-tickets').textContent = state.expanded ? '收起工单' : '查看全部 ' + active.length + ' 张当前报修';
  $('more-tickets').setAttribute('aria-expanded', String(state.expanded));
  $('ticket-review').hidden = review.length === 0;
  $('review-count').textContent = review.length;
  renderTicketList('review-tickets', review);
  $('ticket-archive').hidden = archived.length === 0;
  $('archive-count').textContent = archived.length;
  renderTicketList('archived-tickets', archived);
}

function renderDashboard(data) {
  plan.setResident(data.resident);
  $('my-room').textContent = data.resident.location;
  $('room-assets').innerHTML = data.devices.map(d => '<div class="duty-row"><span>' + e(d.area + ' · ' + d.name) +
    '</span><span>' + e(d.model + ' · 保至 ' + d.warranty_until) + '</span></div>').join('');
  renderMyTickets(data.tickets);
  $('ticket-sync-error').hidden = true;
  $('bulletins').innerHTML = renderIncidents(data.public_incidents);
}
function traceView() {
  $('trace-toggle').hidden = !state.messages?.length;
  $('trace-toggle').setAttribute('aria-expanded', String(state.traceOpen));
  $('trace-panel').hidden = !state.traceOpen;
  if (state.traceOpen) $('trace-panel').innerHTML = renderTrace(state.messages);
}
const isBusy = () => state.sending || state.loading || state.managing;
const activeId = () => state.active?.id || '';

function updateComposer() {
  const disabled = isBusy() || state.messages === null;
  $('send').disabled = disabled || !$('message').value.trim();
  $('message').disabled = disabled;
  $('pick-place').disabled = disabled;
  $('clear-place').disabled = disabled;
}

function renderConversations() {
  const title = $('conversation-title');
  const busy = isBusy();
  title.textContent = state.active?.title || '报修对话';
  title.title = title.textContent;
  $('new-conversation').disabled = busy || state.conversations === null;
  $('conversation-menu').hidden = busy || !state.active;
  $('conversation-list').setAttribute('aria-busy', String(state.loading));
  const rows = state.conversations;
  if (!rows?.length) {
    $('conversation-list').innerHTML = '<p class="empty">' + (rows ? '尚无对话' : '正在读取对话…') + '</p>';
    return;
  }
  $('conversation-list').innerHTML = rows.map(item => {
    const time = item.updated_at
      ? '<time datetime="' + e(item.updated_at) + '">' + e(historyTime.format(new Date(item.updated_at))) + '</time>' : '';
    return '<button type="button" class="conversation-row" data-conversation="' + e(item.id) +
      '" aria-current="' + (item.id === activeId()) + '" title="' + e(item.title) + '"' +
      (busy ? ' disabled' : '') + '><span>' + e(item.title) + '</span>' + time + '</button>';
  }).join('');
}

function remember(item, moveToTop = false) {
  const index = state.conversations.findIndex(row => row.id === item.id);
  if (index === -1 || moveToTop) {
    if (index !== -1) state.conversations.splice(index, 1);
    state.conversations.unshift(item);
  } else {
    state.conversations[index] = item;
  }
}

function updateUrl(id) {
  const url = new URL(location.href);
  if (id) url.searchParams.set('conversation', id);
  else url.searchParams.delete('conversation');
  history.replaceState(null, '', url);
}

function activate(conversation, messages) {
  if (activeId() !== (conversation?.id || '')) {
    if (state.messages !== null) {
      drafts.set(activeId(), {text: $('message').value, location: state.location, retry: state.retry});
    }
    const nextDraft = drafts.get(conversation?.id || '');
    $('message').value = nextDraft?.text || '';
    chooseLocation(nextDraft?.location || '');
    state.retry = nextDraft?.retry || null;
    state.traceOpen = false;
    showPlan(false);
    $('conversation-menu').open = false;
  }
  state.active = conversation;
  state.messages = messages;
  updateUrl(activeId());
}

function toggleHistory(open) {
  $('conversation-rail').dataset.historyOpen = String(open);
  $('history-toggle').setAttribute('aria-expanded', String(open));
}

function readConversation(id) {
  return api('conversation?conversation_id=' + encodeURIComponent(id));
}

async function selectConversation(id) {
  if (isBusy() || (id === activeId() && state.messages !== null)) return;
  state.loading = true;
  renderConversations();
  updateComposer();
  try {
    const {conversation, messages} = await readConversation(id);
    remember(conversation);
    activate(conversation, messages);
    toggleHistory(false);
    notice();
    $('conversation-title').focus({preventScroll: true});
  } catch (error) { notice(error.message, true); }
  finally {
    state.loading = false;
    renderConversations();
    renderChat(true);
  }
}

async function addConversation() {
  if (isBusy() || state.conversations === null) return;
  state.managing = true;
  renderConversations();
  updateComposer();
  try {
    const {conversation} = await api('conversations', {});
    remember(conversation, true);
    activate(conversation, []);
    toggleHistory(false);
    notice();
  } catch (error) { notice(error.message, true); }
  finally {
    state.managing = false;
    renderConversations();
    renderChat(true);
    $('message').focus({preventScroll: true});
  }
}

function renderChat(scroll = false) {
  const messages = [...(state.messages || [])];
  if (state.pending)
    messages.push({role: 'user', content: state.pending});
  let content;
  if (messages.length) {
    content = messages
                                  .map(message => {
                                    const user = message.role === 'user';
                                    return '<div class="msg ' + (user ? 'user' : 'assistant') +
                                        '"><span class="msg-name">' + (user ? '我' : '报修助手') +
                                        '</span><div class="bubble">' + e(message.content) + '</div>' + (user ? '' : turnReceipt(message)) + '</div>';
                                  })
                                  .join('') +
        (state.sending ? '<div class="pending">正在核对并处理…</div>' : '');
  } else if (state.messages === null) {
    content = '<p class="empty">正在读取报修对话…</p>';
  } else {
    content = '<div class="welcome"><h3>哪里需要维修？</h3><p>说说发生的时间、位置和现象，也可以直接查询进度。</p></div><div class="suggestions">' +
        suggestions
            .map(
                ([label], i) => '<button class="suggest" data-suggest="' + i + '" type="button">' + e(label) +
                    icon('link') + '</button>')
            .join('') +
        '</div>';
  }
  $('messages').innerHTML = '<div class="message-column">' + content + '</div>';
  traceView();
  updateComposer();
  if (scroll)
    $('messages').scrollTop = $('messages').scrollHeight;
}

async function load() {
  if (isBusy()) return;
  state.loading = true;
  renderConversations();
  updateComposer();
  try {
    const [dashboard, health, index] = await Promise.allSettled([desk.refresh(), api('health'), api('conversations')]);
    const mode = health.value?.mode;
    $('mode').textContent = mode === 'model' ? health.value.model : mode === 'unconfigured' ? '模型未配置' : '服务未连接';
    $('mode').classList.toggle('connected', mode === 'model');
    if (index.status !== 'fulfilled') throw index.reason;
    state.conversations = index.value.conversations;
    const requested = new URLSearchParams(location.search).get('conversation');
    const matching = state.conversations.find(item => item.id === requested);
    const selected = matching || state.conversations[0];
    if (selected) {
      const {conversation, messages} = await readConversation(selected.id);
      activate(conversation, messages);
    } else activate(null, []);
    if (requested && !matching) notice('该对话已不可用，已返回当前房间的报修工作台。');
    else notice((dashboard.reason || health.reason)?.message || '', true);
  } catch (error) { notice(error.message, true); }
  finally {
    state.loading = false;
    renderConversations();
    renderChat(true);
  }
}
async function submit(event) {
  event.preventDefault();
  const message = $('message').value.trim();
  const place = state.location;
  const text = place ? '【报修位置：' + place + '】\n' + message : message;
  if (!message || isBusy() || state.messages === null)
    return;
  if (text.length > 2000) {
    notice('含位置在内，消息最多可发 2000 字，请缩短后重试。');
    return;
  }
  state.sending = true;
  state.pending = text;
  showPlan(false);
  chooseLocation('');
  $('message').value = '';
  notice();
  renderConversations();
  renderChat(true);
  try {
    if (!state.active) {
      const {conversation} = await api('conversations', {});
      remember(conversation, true);
      state.active = conversation;
      drafts.delete('');
      updateUrl(activeId());
    }
    const retrying = state.retry?.text === text;
    const id = retrying ? state.retry.id : crypto.randomUUID();
    state.retry = {text, id};
    const result = await api('chat', {message: text, request_id: id, conversation_id: activeId()});
    state.active = result.conversation;
    remember(state.active, true);
    state.messages = [...state.messages,
        {role: 'user', content: text}, {role: 'assistant', content: result.reply, trace: result.trace || []}];
    state.retry = null;
    state.pending = null;
    if (retrying) {
      // The first request may have committed before its response was lost.
      try {
        state.messages = (await readConversation(activeId())).messages;
      } catch (error) {
        notice('已收到回复，对话记录暂未核对。' + error.message, true);
      }
    }
    await desk.refreshAfterSave('回复已收到');
  } catch (error) {
    $('message').value = message;
    chooseLocation(place);
    notice(error.message + ' 消息已保留，可再次发送。');
  } finally {
    state.sending = false;
    state.pending = null;
    renderConversations();
    renderChat(true);
    $('message').focus();
  }
}

$('new-conversation').addEventListener('click', addConversation);
$('history-toggle').addEventListener('click', () => toggleHistory($('conversation-rail').dataset.historyOpen !== 'true'));
$('conversation-list').addEventListener('click', event => {
  const item = event.target.closest('[data-conversation]');
  if (item) void selectConversation(item.dataset.conversation);
});

let editing = '';
function dialogError(message) {
  $('conversation-error').textContent = message;
  $('conversation-error').hidden = !message;
}
function manageConversation(action) {
  if (!state.active || isBusy()) return;
  editing = action;
  const deleting = action === 'delete';
  $('conversation-menu').open = false;
  $('conversation-dialog-title').textContent = deleting ? '删除对话' : '重命名对话';
  $('conversation-name-field').hidden = deleting;
  $('conversation-name').required = !deleting;
  $('conversation-name').value = state.active.title;
  $('conversation-delete-note').hidden = !deleting;
  $('conversation-delete-note').textContent = '“' + state.active.title + '”的聊天记录将永久删除。相关工单仍可在工单簿查看。';
  $('conversation-confirm').textContent = deleting ? '删除对话' : '保存';
  $('conversation-confirm').dataset.danger = String(deleting);
  dialogError('');
  $('conversation-dialog').showModal();
  if (deleting) $('conversation-cancel').focus();
  else $('conversation-name').select();
}
$('conversation-cancel').addEventListener('click', () => $('conversation-dialog').close());
$('conversation-dialog').addEventListener('cancel', event => {
  if (state.managing) event.preventDefault();
});
$('conversation-dialog').addEventListener('close', () => {
  if (!state.managing) $('conversation-menu').querySelector('summary').focus({preventScroll: true});
});
$('conversation-menu').addEventListener('keydown', event => {
  if (event.key !== 'Escape' || !$('conversation-menu').open) return;
  $('conversation-menu').open = false;
  $('conversation-menu').querySelector('summary').focus();
});
$('conversation-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (isBusy() || !state.active) return;
  const action = editing;
  const id = activeId();
  const title = $('conversation-name').value.trim();
  if (action === 'rename' && !title) { dialogError('请输入对话名称。'); return; }
  state.managing = true;
  $('conversation-confirm').disabled = $('conversation-cancel').disabled = true;
  dialogError('');
  try {
    const reply = await api('conversations/action', {action, title, conversation_id: id});
    $('conversation-dialog').close();
    if (action === 'rename') {
      state.active = reply.conversation;
      remember(state.active);
    } else {
      state.conversations = state.conversations.filter(item => item.id !== id);
      activate(null, []);
      drafts.delete(id);
      const next = state.conversations[0];
      if (next) {
        try {
          const {conversation, messages} = await readConversation(next.id);
          activate(conversation, messages);
        } catch (error) { notice(error.message, true); }
      }
      await desk.refreshAfterSave('对话已删除');
    }
  } catch (error) { dialogError(error.message); }
  finally {
    state.managing = false;
    $('conversation-confirm').disabled = $('conversation-cancel').disabled = false;
    renderConversations();
    renderChat(true);
    if (!$('conversation-dialog').open) $('conversation-title').focus({preventScroll: true});
  }
});

document.addEventListener('click', event => {
  const source = event.target.closest('[data-source-conversation]');
  if (source && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
    event.preventDefault();
    if (!isBusy()) {
      $('detail').close();
      void selectConversation(source.dataset.sourceConversation);
    }
    return;
  }
  const menu = $('conversation-menu');
  if (!menu.contains(event.target)) menu.open = false;
  const button = event.target.closest('button');
  if (!button) return;
  if (button.dataset.conversationAction) manageConversation(button.dataset.conversationAction);
  if (button.dataset.suggest !== undefined) {
    const suggestion = suggestions[Number(button.dataset.suggest)];
    if (suggestion[1]) {
      chooseLocation('');
      $('message').value = suggestion[1];
    }
    renderChat();
    $('message').focus();
  }
  if (button.id === 'more-tickets') {
    state.expanded = !state.expanded;
    renderMyTickets(desk.data.tickets);
  }
  if (button.id === 'trace-toggle') {
    state.traceOpen = !state.traceOpen;
    traceView();
  }
});
$('message').addEventListener('input', updateComposer);
$('message').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    $('composer').requestSubmit();
  }
});
$('composer').addEventListener('submit', submit);

let syncing = false;
async function syncTickets() {
  if ($('workspace').hidden || document.hidden || syncing) return;
  syncing = true;
  try {
    await desk.refresh();
  } catch (error) {
    $('ticket-sync-error').textContent = '工单更新失败。' + error.message;
    $('ticket-sync-error').hidden = false;
  } finally { syncing = false; }
}
window.addEventListener('focus', syncTickets);
document.addEventListener('visibilitychange', syncTickets);
window.setInterval(syncTickets, 15000);

renderChat();
renderConversations();
void desk.start(load);
