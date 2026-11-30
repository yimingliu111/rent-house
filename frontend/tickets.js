import {escapeText as e} from './api.js';
import {icon} from './icons.js';
import {nextHandoff} from './handoff.js';
import {completionDetails} from './completion.js';

export const statuses = {
  pending: '待调度',
  assigned: '待接单',
  accepted: '处理中',
  review: '待租客验收',
  urgent: '紧急待处理',
  closed: '已结单'
};
export const categories = {
  plumbing: '水暖',
  electrical: '电气',
  hvac: '空调',
  gas: '燃气具',
  lock: '门锁',
  handyman: '综合小修',
  general: '综合排查'
};
const operations = {
  waive_fee: '复核后免收租客费用',
  accept_fee: '同意模拟自费维修 80 元',
  record_accept: '登记师傅已接单',
  record_complete: '登记师傅已完工',
  complete: '提交处理结果',
  take: '认领工单',
  confirm: '确认已解决'
};
const tag = ticket => '<span class="tag" data-status="' + e(ticket.status) + '">' +
    e(statuses[ticket.status] || ticket.status) + '</span>';
const empty = text => '<p class="empty">' + e(text) + '</p>';

function handoffCue(ticket, detail = false) {
  const next = nextHandoff(ticket);
  return '<span class="ticket-next' + (detail ? ' ticket-next-detail' : '') +
      '" data-urgent="' + Boolean(next.urgent) + '" data-closed="' + (ticket.status === 'closed') +
      '"><span class="ticket-next-label">下一步</span><span class="ticket-next-owner">' + e(next.recipient) +
      '</span><span class="ticket-next-action">' + e(next.action) + '</span></span>';
}

function ticketRow(ticket, extraClass = '') {
  return '<button type="button" class="ticket-row ' + extraClass + '" data-ticket="' + e(ticket.id) + '">' +
      '<span class="status-line"><span class="ident">' + e(ticket.id) + '</span>' + tag(ticket) + '</span>' +
      '<strong>' + e(ticket.title) + '</strong><span class="small">' +
      e(ticket.location || '位置待补充') + '</span>' + handoffCue(ticket) + '</button>';
}

export function renderMine(tickets, emptyMessage = '') {
  return tickets.length ? tickets.map(ticket => ticketRow(ticket)).join('') :
    emptyMessage ? empty(emptyMessage) : '';
}

export function renderIncidents(incidents) {
  if (!incidents.length)
    return empty('当前没有公共维修公告。');
  return incidents.map(item => '<article class="notice-item"><strong>' + e(item.title) +
      '</strong><p>' + e(item.location + ' · ' + item.description) + '</p></article>').join('');
}

export function renderQueue(tickets, filter, query, bucket = '') {
  const term = query.trim().toLowerCase();
  const list = tickets.filter(ticket => (!filter || ticket.status === filter) && [
    ticket.id, ticket.title, ticket.description, ticket.location, ticket.assignee
  ].some(value => String(value || '').toLowerCase().includes(term)));
  if (!list.length)
    return empty(filter || term || bucket ? '没有符合当前筛选条件的工单。' : '当前没有待处理的报修。');
  const rows = list.map(
      ticket => '<tr><td><button type="button" class="table-link" data-ticket="' + e(ticket.id) + '">' +
          e(ticket.title) + '</button><div class="ident">' + e(ticket.id) + '</div></td><td>' +
          e(ticket.location) + '</td><td>' + tag(ticket) + '</td><td>' + e(ticket.assignee || '待分配') +
          '</td><td>' + e(ticket.slot || '未预约') + '</td><td><button class="icon-button" data-ticket="' +
          e(ticket.id) + '" aria-label="查看工单 ' + e(ticket.id) + '">' + icon('arrow') +
          '</button></td></tr>');
  return '<table class="queue-table"><thead><tr><th>报修工单</th><th>位置</th><th>状态</th><th>负责人</th><th>上门时段</th><th aria-label="工单详情"></th></tr></thead><tbody>' +
      rows.join('') + '</tbody></table>' + list.map(ticket => ticketRow(ticket, 'staff-row')).join('');
}

export function detailHTML(ticket) {
  const events = ticket.events || [];
  const fields = {
    故障现象: ticket.description,
    报修位置: ticket.location,
    工种: categories[ticket.category] || ticket.category,
    优先级: ticket.priority === 'urgent' ? '紧急' : '普通',
    负责人: ticket.assignee || '待分配',
    [ticket.slot && ['review', 'closed'].includes(ticket.status) ? '上次预约' : '预约时段']: ticket.slot || '未预约'
  };
  const assessment = ticket.assessment;
  const source = ticket.source_conversation_available && ticket.source_conversation_id
    ? '<p class="ticket-source"><a data-source-conversation="' + e(ticket.source_conversation_id) +
      '" href="/resident/?conversation=' + encodeURIComponent(ticket.source_conversation_id) + '">查看来源对话</a></p>' : '';
  if (assessment) {
    fields['取证摘要'] = assessment.facts;
    const asset = assessment.asset;
    fields['设备台账'] = asset ? asset.id + ' · ' + asset.location + ' · ' + asset.name + ' · ' + asset.model :
      (assessment.reported_model ? '租客提供 ' + assessment.reported_model + '，台账待核对' : '未关联特定设备');
    fields['保修记录'] = asset ? assessment.warranty + '（保至 ' + asset.warranty_until + '） · ' + asset.service_record : '待核对';
    fields['适用手册'] = assessment.manuals?.join('、') || '暂无已匹配条目';
    if (assessment.preparation?.length) fields['排查与备件提示'] = assessment.preparation.join(' ');
    if (assessment.dispatch) fields['派单时核对'] = assessment.dispatch;
    const hasReport = Boolean(ticket.repair_reports?.length);
    fields[hasReport ? '报修费用评估' : '费用归属'] = assessment.payer;
    fields[hasReport ? '费用评估依据' : '判定依据'] = assessment.rule + ' · ' + assessment.basis;
    if (assessment.assessed_on) fields['核对日期'] = assessment.assessed_on;
  } else fields['取证摘要'] = '历史工单，详见原始描述与处理记录。';
  if (ticket.constraints)
    fields['租客要求'] = ticket.constraints;
  if (ticket.incident_id)
    fields['关联公共单'] = ticket.incident_id;
  const feeAction = (ticket.actions || []).find(key => key === 'accept_fee' || key === 'waive_fee');
  const feeReview = feeAction ? '<section class="fee-review"><h2>' +
      (feeAction === 'accept_fee' ? '费用二次确认' : '费用复核') + '</h2><p>' +
      e(assessment.rule + ' · ' + assessment.basis) + '</p><button type="button" class="action" data-operation="' +
      e(feeAction) + '">' + e(operations[feeAction]) + '</button>' +
      (feeAction === 'accept_fee' ? '<p>确认费用后，可在报修对话里选择新的上门时间。</p>' : '') + '</section>' : '';
  const returnForm = ticket.actions?.includes('reopen') ? `
    <details class="reopen-details" id="reopen-details">
      <summary>仍需维修</summary>
      <form id="reopen-form">
        <label for="reopen-note">哪些问题仍然存在？</label>
        <textarea id="reopen-note" name="note" rows="2" maxlength="3000" required
          placeholder="例如：更换阀门后，接口还在滴水。"></textarea>
        <button type="submit" class="action" data-operation="reopen">提交返修</button>
      </form>
    </details>` : '';
  return '<div class="status-line"><span class="ident">' + e(ticket.id) + '</span>' + tag(ticket) +
      '</div><h3>' + e(ticket.title) + '</h3>' + source + handoffCue(ticket, true) + feeReview +
      (ticket.actions?.includes('confirm') ? '<div class="vertical-actions"><button type="button" class="action" data-operation="confirm">' +
        e(operations.confirm) + '</button></div>' : '') + returnForm +
      '<dl>' +
      Object.entries(fields)
          .map(([key, value]) => '<dt>' + key + '</dt><dd>' + e(value || '未登记') + '</dd>')
          .join('') +
      '</dl>' +
      completionDetails(ticket) +
      '<h2>处理记录</h2>' +
      (events.length ? '<ol class="timeline">' +
               events
                   .map(
                       event =>
                           '<li><time>' + e(event.time) + '</time><span>' + e(event.text) + '</span></li>')
                   .join('') +
               '</ol>' :
                       empty('暂无处理记录。')) +
      '<div class="vertical-actions">' +
      (ticket.actions || [])
          .filter(key => operations[key] && key !== feeAction && key !== 'confirm')
          .map(
              key => '<button type="button" class="action" data-operation="' + key + '">' +
                  e(operations[key]) + '</button>')
          .join('') +
      '</div>' +
      '<p id="operation-receipt" class="operation-receipt" role="status"></p>' +
      '<p id="operation-error" class="detail-error" role="alert"></p>';
}
