import {escapeText as e} from './api.js';

const responsibilities = {
  resident: '租客',
  landlord: '房东',
  property: '物业'
};

export function needsResponsibility(ticket) {
  return ticket.repair_reports?.[0]?.stage === 'review';
}

const statuses = {
  pending: 'Agent 正在核对双方描述',
  awaiting: '等待租客与师傅反馈',
  confirmed: '租客和师傅均已认同',
  review: '已转管家复核',
  resolved: '管家已复核'
};

export function responsibilitySummary(report) {
  const agent = report.agent || {};
  return `<p class="repair-meta">${e(statuses[report.stage])}</p>
    ${agent.label ? `<p><strong>Agent 初判 · ${e(agent.label)}</strong></p>
      <p>${e(agent.basis)}</p>
      ${agent.resident_quote ? '<p class="repair-meta">租客原话「' + e(agent.resident_quote) + '」</p>' : ''}
      ${agent.technician_quote ? '<p class="repair-meta">师傅原话「' + e(agent.technician_quote) + '」</p>' : ''}` : ''}
    ${report.party ? `<p><strong>管家结论 · ${e(report.responsibility)}</strong></p><p>${e(report.basis)}</p>` : ''}`;
}

export function responsibilityResponse(report, actor) {
  const own = report.responses[actor];
  if (own?.choice)
    return own.choice === 'accepted' ? '<p>你已认同这次初判。</p>' : '<p>你的说明已提交给管家。</p>';
  const hasShares = Object.keys(report.agent?.shares || {}).length > 0;
  return `
    ${hasShares ? `<form class="repair-form" data-ticket-form="responsibility_response" id="accept-responsibility"
        data-report-id="${e(report.id)}">
      <input type="hidden" name="choice" value="accepted">
      <button type="submit" class="action">认同责任划分</button>
    </form>` : ''}
    <details class="repair-history" id="responsibility-objection">
      <summary>${hasShares ? '对责任划分有异议' : '补充现场或责任说明'}</summary>
      <form class="repair-form" data-ticket-form="responsibility_response" id="dispute-responsibility"
          data-report-id="${e(report.id)}">
        <input type="hidden" name="choice" value="disputed">
        <label for="responsibility-objection-note">说明</label>
        <textarea id="responsibility-objection-note" name="note" required rows="3" maxlength="3000"
          placeholder="写明哪项结论需要核对，以及你掌握的情况。"></textarea>
        <button type="submit" class="action">提交管家复核</button>
      </form>
    </details>`;
}

export function completionDetails(ticket) {
  const actions = ticket.actions || [];
  const reports = ticket.repair_reports || [];
  const latest = reports[0];
  const share = actions.includes('share_completion') ? `
    <section class="repair-block" aria-labelledby="share-completion-title">
      <h2 id="share-completion-title">请师傅填写完工描述</h2>
      <form class="repair-form" id="share-completion" data-ticket-form="share_completion">
        ${ticket.worker_id
          ? '<p>维修师傅 · ' + e(ticket.assignee) + '</p>'
          : '<label for="technician-name">实际维修师傅姓名</label><input id="technician-name" name="note" required maxlength="60">'}
        <button type="submit" class="action">生成完工上报链接</button>
      </form>
      <div id="completion-link" class="repair-form" hidden>
        <label for="completion-url">本机完工链接 · 48 小时有效</label>
        <input id="completion-url" readonly>
        <div class="repair-actions">
          <button type="button" id="copy-completion" class="icon-text">复制链接</button>
          <a id="open-completion" target="_blank" rel="noopener noreferrer">打开完工表单</a>
        </div>
        <p>请交给维修师傅填写。提交完工描述后，可用同一链接查看初判并反馈，期限为 7 天。</p>
        <p id="copy-completion-status" role="status"></p>
      </div>
    </section>` : '';
  if (!latest) return share;
  const savedShares = latest.party ? latest.shares : latest.agent?.shares;
  const review = actions.includes('set_responsibility') ? `
    <form id="responsibility-form" class="repair-form" data-ticket-form="set_responsibility"
          data-report-id="${e(latest.id)}" aria-label="管家复核责任">
      <fieldset class="repair-shares">
        <legend>责任比例（%）</legend>
        ${Object.entries(responsibilities).map(([party, label]) => `
          <label for="share-${party}">${label}
            <input id="share-${party}" name="${party}" type="number" inputmode="numeric" min="0" max="100" step="1"
              value="${e(savedShares?.[party] ?? 0)}">
          </label>`).join('')}
      </fieldset>
      <label for="responsibility-basis">判定依据</label>
      <textarea id="responsibility-basis" name="note" required rows="3" maxlength="3000"
        placeholder="记录管家核实到的情况，以及更改或维持比例的理由。">${e(latest.basis)}</textarea>
      <p>比例合计应为 100%。证据不足时，可登记为待核实。</p>
      <div class="repair-actions">
        <button type="submit" class="action">保存复核结论</button>
        <button type="submit" class="icon-text" data-unresolved>登记待核实</button>
      </div>
    </form>` : '';
  const objections = document.body.dataset.portal === 'manager' ? Object.entries(latest.responses)
    .filter(([, answer]) => answer.choice === 'disputed')
    .map(([actor, answer]) => `<p><strong>${actor === 'resident' ? '租客说明' : '师傅说明'}</strong> · ${e(answer.note)}</p>`).join('') : '';
  const response = document.body.dataset.portal === 'resident' &&
    (actions.includes('responsibility_response') || latest.responses.resident.choice)
    ? responsibilityResponse(latest, 'resident') : '';
  const record = report => `
    <article class="repair-report">
      <p class="repair-meta">${e(report.technician)} · <time datetime="${e(report.submitted_at)}">${e(report.submitted_at.replace('T', ' ').slice(0, 16))}</time></p>
      <p>${e(report.description)}</p>
      ${responsibilitySummary(report)}
    </article>`;
  const history = reports.length > 1 ? `<details class="repair-history"><summary>以往完工记录</summary>
    ${reports.slice(1).map(record).join('')}</details>` : '';
  return `<section class="repair-block" aria-labelledby="completion-title">
    <h2 id="completion-title">师傅完工描述与责任</h2>${record(latest)}${objections}${review}${response}${history}
  </section>` + share;
}
