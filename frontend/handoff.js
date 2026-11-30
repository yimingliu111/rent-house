/** The office view groups work by hand-off stage, independently of exact status. */
import {needsResponsibility} from './completion.js';

const buckets = [
  {key: 'awaiting', label: '待接手', states: ['pending', 'urgent', 'assigned']},
  {key: 'working', label: '处理中', states: ['accepted']},
  {key: 'confirm', label: '待租客验收', states: ['review']},
  {key: 'responsibility', label: '责任待核定', matches: needsResponsibility},
  {key: 'archived', label: '已归档', states: ['closed']},
];

export function ticketsForBucket(tickets, filter = '') {
  const bucket = buckets.find(item => item.key === filter);
  if (bucket?.matches) return tickets.filter(bucket.matches);
  return tickets.filter(ticket => bucket ? bucket.states.includes(ticket.status) :
    ticket.status !== 'closed' && ticket.status !== 'review');
}

/** Describe the hand-off from the stored state. Priority never masks who now owns it. */
export function nextHandoff(ticket) {
  if (ticket.assessment?.fee_state === 'awaiting' && ticket.priority !== 'urgent')
    return {recipient: '租客', action: '核对费用并二次确认'};
  if (ticket.assessment?.fee_state === 'disputed' && ticket.priority !== 'urgent')
    return {recipient: '管家', action: '复核费用争议'};
  const owner = ticket.assignee || '值班管家';
  switch (ticket.status) {
    case 'urgent':
      return {recipient: owner, action: ticket.incident_id ? '在楼栋告警中跟进' : '接手险情', urgent: true};
    case 'pending':
      if (ticket.incident_id) return {recipient: owner, action: '跟进公共故障'};
      if (ticket.category === 'lock') return {recipient: owner, action: '核验入户权限'};
      return {recipient: owner, action: '协调处理'};
    case 'assigned':
      return {recipient: owner, action: '确认接单'};
    case 'accepted':
      return {
        recipient: owner,
        action: ticket.priority === 'urgent' ? '跟进紧急处置' : '处理并反馈',
        urgent: ticket.priority === 'urgent',
      };
    case 'review':
      return {recipient: '租客', action: '确认解决或提交返修'};
    case 'closed':
      return {recipient: '已归档', action: '无需操作'};
    default:
      return {recipient: owner, action: '核对当前进度'};
  }
}

/** Keep the buttons mounted so refreshing live counts preserves keyboard focus. */
export function mountHandoff(container, onFilter) {
  let selected = '';
  const ledger = document.createElement('div');
  ledger.className = 'handoff-ledger';
  ledger.setAttribute('role', 'group');
  ledger.setAttribute('aria-label', '按交接阶段筛选工单');

  const controls = buckets.map(bucket => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'handoff-stage';
    button.dataset.stage = bucket.key;
    const label = document.createElement('span');
    label.className = 'handoff-stage-label';
    label.textContent = bucket.label;
    const count = document.createElement('span');
    count.className = 'handoff-count';
    count.setAttribute('aria-hidden', 'true');
    count.textContent = '—';
    button.append(label, count);
    button.setAttribute('aria-pressed', 'false');
    button.addEventListener('click', () => onFilter(selected === bucket.key ? '' : bucket.key));
    ledger.append(button);
    return {bucket, button, count};
  });
  container.replaceChildren(ledger);

  return {
    render(tickets, filter = '') {
      selected = filter;
      for (const {bucket, button, count} of controls) {
        const items = Array.isArray(tickets) ? ticketsForBucket(tickets, bucket.key) : null;
        count.textContent = items ? String(items.length) : '—';
        button.disabled = !items;
        button.setAttribute('aria-pressed', String(filter === bucket.key));
        const urgentCount = items?.filter(ticket =>
          ticket.priority === 'urgent' && ['urgent', 'accepted'].includes(ticket.status)
        ).length || 0;
        const summary = items ? bucket.label + '，' + items.length + ' 张工单' : bucket.label;
        const label = summary + (urgentCount ? '，其中 ' + urgentCount + ' 张紧急' : '');
        button.setAttribute('aria-label', label);
        button.title = label;
        button.classList.toggle('has-urgency', urgentCount > 0);
      }
    }
  };
}
