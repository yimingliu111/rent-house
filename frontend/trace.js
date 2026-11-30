import {escapeText} from './api.js';
import {statuses} from './tickets.js';

const lookups = {tickets: '住户工单', devices: '设备档案', manuals: '维修手册', incidents: '公共故障'};
const changes = {append: '补充情况', escalate: '紧急升级', reschedule: '调整预约', link: '关联公共故障', close: '关闭工单', reopen: '登记返修'};
const caption = call => {
  if (call.tool === 'lookup_records') return '查询' + (lookups[call.args?.kind] || '业务记录');
  if (call.tool === 'find_workers') return '查询维修排班';
  if (call.tool === 'create_ticket') return '创建工单';
  if (call.tool === 'update_ticket') return changes[call.args?.action] || '更新工单';
  return String(call.tool || '业务工具');
};
const writes = call => call.tool === 'create_ticket' || call.tool === 'update_ticket';
const hasTicket = call => writes(call) && call.result?.ok === true &&
    typeof call.result.ticket?.id === 'string' && call.result.ticket.id.length > 0;
const callsOf = message => Array.isArray(message?.trace) ? message.trace.filter(call => call && typeof call === 'object') : [];

function outcome(call) {
  const result = call.result;
  if (result?.ok === false) return result.error || '操作未成功';
  if (result?.ok !== true) return '结果未确认';
  if (hasTicket(call)) {
    const ticket = result.ticket;
    return [ticket.id, statuses[ticket.status] || ticket.status].filter(Boolean).join(' · ');
  }
  if (Array.isArray(result.records)) {
    return result.records.length === 0 ? '未查到匹配记录' : '查到 ' + result.records.length + ' 条记录';
  }
  if (Array.isArray(result.workers)) {
    return result.workers.length === 0 ? '暂无匹配师傅' : '查到 ' + result.workers.length + ' 位可约师傅';
  }
  return writes(call) ? '返回成功，未提供工单号' : '已返回结果';
}

function renderCall(call) {
  const json = JSON.stringify({tool: call.tool, args: call.args, result: call.result}, null, 2);
  const tone = call.result?.ok === false ? ' trace-failure' : '';
  return '<details class="trace-call' + tone + '"><summary><span>' + escapeText(caption(call)) +
      '</span><small>' + escapeText(outcome(call)) + '</small></summary><pre>' +
      escapeText(json) + '</pre></details>';
}

export function renderTrace(messages) {
  const replies = (messages || []).filter(message => message.role === 'assistant');
  const current = callsOf(replies[replies.length - 1]);
  const previous = replies.slice(0, -1).map(callsOf).filter(calls => calls.length);
  const currentHTML = current.length
      ? '<div class="trace-heading">最近一次回复 · ' + current.length + ' 次工具调用</div>' +
          current.map(renderCall).join('')
      : '<p class="trace-empty">' + (replies.length ? '最近一次回复未调用工具。' : '当前对话暂无工具调用。') + '</p>';
  if (!previous.length) return currentHTML;
  const history = previous.reverse().map(calls =>
      '<div class="trace-batch">' + calls.map(renderCall).join('') + '</div>').join('');
  return currentHTML + '<details class="trace-history"><summary>更早的工具记录</summary>' + history + '</details>';
}

function ticketReceipt(call) {
  const ticket = call.result.ticket;
  const facts = [statuses[ticket.status] || ticket.status, ticket.assignee, ticket.slot].filter(Boolean);
  return '<button type="button" class="receipt-link" data-ticket="' + escapeText(ticket.id) +
      '" aria-label="查看工单 ' + escapeText(ticket.id) + '"><span class="receipt-id">' + escapeText(ticket.id) +
      '</span><span>' + escapeText(facts.join(' · ')) + '</span><span class="receipt-arrow" aria-hidden="true">↗</span></button>';
}

export function turnReceipt(message) {
  if (message?.role !== 'assistant') return '';
  const calls = callsOf(message);
  if (!calls.length) return '';
  // Multiple writes to one ticket show its final confirmed state for this turn.
  const tickets = new Map();
  for (const call of calls.filter(hasTicket)) tickets.set(call.result.ticket.id, call);
  const pieces = Array.from(tickets.values(), ticketReceipt);
  const failures = calls.filter(call => call.result?.ok !== true || (writes(call) && !hasTicket(call)));
  for (const call of failures) {
    pieces.push('<div class="receipt-line receipt-warning">' + escapeText(caption(call)) + ' · ' +
        escapeText(outcome(call)) + '</div>');
  }
  if (!tickets.size && !failures.length) {
    const facts = calls.map(call => caption(call) + ' · ' + outcome(call));
    pieces.push('<div class="receipt-line">' + Array.from(new Set(facts)).map(escapeText).join('<br>') + '</div>');
  }
  return '<div class="turn-receipt">' + pieces.join('') + '</div>';
}
