import {api, escapeText as e} from '../api.js';
import {mountHandoff, ticketsForBucket} from '../handoff.js';
import {renderQueue, statuses} from '../tickets.js';
import {$, notice, workspace} from '../app.js';
import {mountReference} from './reference.js';

const labels = {normal: '正常', repair: '有报修', urgent: '紧急'};
const alertLabels = {alert: '紧急待接手', responding: '物业排查中', resolved: '已恢复'};
const alertTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'
});
let room = '', worker = '', stage = '', refreshing = false;
const reference = mountReference();
const desk = workspace(renderDashboard, reference.refresh);
const ledger = mountHandoff($('handoff'), bucket => {
  stage = bucket;
  $('filter-state').value = bucket === 'archived' ? 'closed' : bucket === 'confirm' ? 'review' : '';
  renderTickets();
});
for (const [value, label] of Object.entries(statuses)) $('filter-state').add(new Option(label, value));

function renderTickets() {
  if (!desk.data) return;
  const subject = desk.data.room_statuses.find(r => r.room === room);
  const scoped = desk.data.tickets.filter(t =>
    (!subject || t.resident === subject.resident_id) && (!worker || t.worker_id === worker));
  ledger.render(scoped, stage);
  const title = {archived: '已归档工单', confirm: '待租客验收', responsibility: '责任待核定'}[stage] || '当前报修';
  $('queue-title').textContent = (subject?.room || '公寓') + ' · ' + title;
  $('clear-room').hidden = !subject;
  const html = renderQueue(ticketsForBucket(scoped, stage),
    $('filter-state').value, $('filter-text').value, stage || room);
  updateHTML($('queue'), html);
}

// Keep mounted form controls and keyboard focus when the periodic refresh has no changes.
const lastMarkup = new WeakMap();
function updateHTML(element, html) {
  if (lastMarkup.get(element) === html) return;
  const focused = element.contains(document.activeElement) ? document.activeElement : null;
  element.innerHTML = html;
  lastMarkup.set(element, html);
  if (focused) {
    const key = Object.keys(focused.dataset).find(key => ['ticket', 'room', 'duty', 'alert'].includes(key));
    if (key) {
      const next = [...element.querySelectorAll('[data-' + key + ']')].find(el => el.dataset[key] === focused.dataset[key]);
      next?.focus({preventScroll: true});
    }
  }
}

function renderUrgentTickets(tickets, rooms) {
  const section = $('urgent-room-tickets');
  const pending = tickets.filter(t =>
    (t.priority === 'urgent' || t.status === 'urgent') && t.actions.includes('take'));
  const roomByResident = new Map(rooms.map(r => [r.resident_id, r.room]));
  section.hidden = pending.length === 0;
  updateHTML(section, pending.map(t => `<article class="building-alert" data-state="urgent">
    <div><h2>${e(roomByResident.get(t.resident) || t.location)} · 紧急报修待接手</h2>
      <p>${e(t.title)}</p>
      <p class="alert-evidence"><span class="alert-reference">${e(t.id)}</span> · ${e(t.location)}</p></div>
    <button type="button" class="action" data-ticket="${e(t.id)}">查看紧急工单</button>
  </article>`).join(''));
}

function renderAlerts(alerts) {
  $('building-alerts').hidden = alerts.length === 0;
  const pending = alerts.filter(alert => alert.status !== 'resolved');
  const recent = alerts.filter(alert => alert.status === 'resolved');
  $('resolved-building-alerts').hidden = recent.length === 0;
  $('resolved-alert-summary').textContent = '已恢复告警（' + recent.length + '）';
  function alertCard(alert) {
    const time = alert.resolved_at || alert.created_at;
    const action = alert.actions[0];
    const label = action === 'acknowledge' ? '接手紧急检修' :
      alert.kind === 'power' ? '确认供电恢复' : '确认供水恢复';
    const rooms = alert.rooms.map(room => '<span class="alert-reference">' + e(room) + '</span>').join('、');
    return `<article class="building-alert" data-state="${alert.status === 'resolved' ? 'normal' : 'urgent'}">
      <div>
        <h2>${e(alert.title)}</h2>
        <p><strong>${e(alertLabels[alert.status])}</strong> · ${e(alert.description)}</p>
        <p class="alert-evidence"><span class="alert-reference">${e(alert.id)}</span> ·
          <time class="alert-reference" datetime="${e(time)}">${e(alertTime.format(new Date(time)))}</time>
          · <span class="alert-reference">${e(alert.report_count)} 户报修</span> · ${rooms}</p>
      </div>
      ${action ? `<button type="button" class="action" data-alert="${e(alert.id)}" data-incident-action="${e(action)}">${e(label)}</button>` : ''}
    </article>`;
  }
  updateHTML($('active-building-alerts'), pending.map(alertCard).join(''));
  updateHTML($('resolved-alert-list'), recent.map(alertCard).join(''));
}

function roomTile(r) {
  const label = labels[r.status];
  const details = [
    r.urgent_count ? r.urgent_count + ' 张紧急' : '',
    r.open_count ? r.open_count + ' 张在修' : '',
    r.review_count ? r.review_count + ' 张待租客验收' : ''
  ].filter(Boolean).join(' / ') || '无当前报修';
  return '<button type="button" class="door" data-room="' + e(r.room) + '" data-state="' + e(r.status) +
    '" aria-pressed="' + (room === r.room) + '" aria-controls="queue"><span class="door-number">' + e(r.room) + '</span>' +
    '<span class="door-state"><i aria-hidden="true"></i>' + e(label || '待核对') + '</span><span class="door-count">' + e(details) + '</span></button>';
}

function renderBoard(rooms) {
  $('room-total').textContent = rooms.length + ' 间房 · 选择房间查看工单';
  for (const key of Object.keys(labels)) {
    $(key + '-count').textContent = rooms.filter(r => r.status === key).length;
  }
  const floors = new Map();
  for (const item of [...rooms].sort((a, b) => a.room.localeCompare(b.room, 'zh-CN', {numeric: true}))) {
    const match = item.room.match(/^(.*栋)(\d+)(\d{2})$/);
    const group = match ? match[1] + ' · ' + Number(match[2]) + ' 层' : '房间';
    if (!floors.has(group)) floors.set(group, []);
    floors.get(group).push(item);
  }
  let html = '';
  for (const [floor, items] of floors) {
    html += '<section class="room-floor"><h3>' + e(floor) + '</h3><div class="room-doors">' +
      items.map(roomTile).join('') + '</div></section>';
  }
  updateHTML($('room-board'), html || '<p class="empty">目前没有已登记的房间。</p>');
}

function renderDashboard(data) {
  const directory = data.worker_directory;
  if (!data.room_statuses.some(r => r.room === room)) room = '';
  if (!directory.some(w => w.id === worker)) worker = '';
  updateHTML($('worker-id'), '<option value="">全部师傅</option>' + directory.map(w =>
    '<option value="' + e(w.id) + '">' + e(w.name + ' · ' + w.skill) + '</option>').join(''));
  $('worker-id').value = worker;
  updateHTML($('duty-list'), directory.map(w =>
    '<div class="duty-row"><span><b>' + e(w.name) + '</b> · ' + e(w.skill) + ' · ' +
    (w.available ? '在岗' : '请假') + '</span><button class="icon-text" data-duty="' + e(w.id) +
    '" data-available="' + !w.available + '">' + (w.available ? '设为请假' : '恢复在岗') + '</button></div>'
  ).join(''));
  renderUrgentTickets(data.tickets, data.room_statuses);
  renderAlerts(data.building_alerts || []);
  renderBoard(data.room_statuses);
  renderTickets();
}

function chooseRoom(value) {
  room = value;
  const status = desk.data.room_statuses.find(r => r.room === value);
  stage = status?.review_count && !status.open_count ? 'confirm' : '';
  worker = '';
  $('worker-id').value = $('filter-text').value = '';
  $('filter-state').value = stage === 'confirm' ? 'review' : '';
  renderBoard(desk.data.room_statuses);
  renderTickets();
}
$('room-board').addEventListener('click', event => {
  const target = event.target.closest('[data-room]');
  if (target) chooseRoom(room === target.dataset.room ? '' : target.dataset.room);
});
$('clear-room').addEventListener('click', () => chooseRoom(''));
$('worker-id').addEventListener('change', event => { worker = event.target.value; renderTickets(); });
$('filter-text').addEventListener('input', renderTickets);
$('filter-state').addEventListener('change', event => {
  const value = event.target.value;
  stage = value === 'closed' ? 'archived' : value === 'review' ? 'confirm' : '';
  renderTickets();
});
$('building-alerts').addEventListener('click', async event => {
  const button = event.target.closest('button[data-alert]');
  if (!button) return;
  button.disabled = true;
  try {
    await api('incidents/action', {incident_id: button.dataset.alert, action: button.dataset.incidentAction});
    if (button.dataset.incidentAction === 'resolve') notice('已登记恢复，关联工单进入待租客确认。');
    await desk.refreshAfterSave('楼栋告警已更新');
  } catch (error) { notice(error.message, true); }
  finally { button.disabled = false; }
});
$('duty-list').addEventListener('click', async event => {
  const button = event.target.closest('button[data-duty]');
  if (!button) return;
  button.disabled = true;
  try {
    const {reassigned, pending} = await api('duty', {
      worker_id: button.dataset.duty, available: button.dataset.available === 'true'
    });
    if (reassigned || pending) notice('排班已更新。' + reassigned + ' 单改派给备班，' + pending + ' 单交管家重新协调。');
    await desk.refreshAfterSave('排班已保存');
  } catch (error) { notice(error.message, true); }
  finally { button.disabled = false; }
});

let started = false;
async function refreshBoard() {
  if (!started || refreshing || document.hidden) return;
  refreshing = true;
  $('queue-refresh').disabled = true;
  try {
    await Promise.all([desk.refresh(), reference.refresh()]);
    $('room-update').removeAttribute('title');
    $('room-update').textContent = '更新于 ' + new Intl.DateTimeFormat('zh-CN', {
      hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Shanghai'
    }).format(new Date());
  } catch (error) {
    $('room-update').textContent = desk.data ? '刷新失败，保留上次房态' : '房态暂未载入';
    $('room-update').title = error.message;
  } finally { refreshing = false; $('queue-refresh').disabled = false; }
}
$('queue-refresh').addEventListener('click', refreshBoard);
$('ref-refresh').addEventListener('click', refreshBoard);
window.addEventListener('focus', refreshBoard);
window.addEventListener('hashchange', () => {
  reference.route();
  if (started) void reference.refresh();
});
document.addEventListener('visibilitychange', refreshBoard);
window.setInterval(refreshBoard, 15000);
void desk.start(async () => { started = true; reference.route(); await refreshBoard(); });
