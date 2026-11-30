import {api} from '../api.js';
import {responsibilityResponse, responsibilitySummary} from '../completion.js';

const $ = id => document.getElementById(id);
const token = location.hash.slice(1);
const form = $('completion-form');
const description = $('completion-description');
const errorMessage = $('completion-error');
const submit = form.querySelector('button');
const retry = $('completion-retry');
let submitted = false, settled = false, busy = false, refreshing = false, version = 0;
let previousOutcome = '', previousControls = '';

function showError(error) {
  errorMessage.hidden = false;
  errorMessage.textContent = error.message;
}

function showReport(report) {
  const ticket = $('completion-ticket');
  ticket.textContent = '工单 ' + report.ticket_id + ' · ' + report.technician;
  ticket.hidden = false;
  submitted = report.submitted;
  form.hidden = report.submitted;
  $('completion-message').textContent = report.submitted ? '完工描述已提交。' : '';
  $('completion-verdict').hidden = !report.submitted;
  if (!report.verdict) return;
  const verdict = report.verdict;
  settled = ['confirmed', 'resolved'].includes(verdict.stage);
  const outcome = responsibilitySummary(verdict);
  if (previousOutcome !== outcome) {
    $('completion-outcome').innerHTML = outcome;
    previousOutcome = outcome;
  }
  const controls = verdict.can_respond || verdict.responses.technician.choice
    ? responsibilityResponse(verdict, 'technician') : '';
  if (previousControls !== controls) {
    $('completion-response').innerHTML = controls;
    previousControls = controls;
  }
}

async function load() {
  if (busy) return;
  busy = true;
  errorMessage.hidden = retry.hidden = true;
  $('completion-message').textContent = '正在核对工单…';
  try {
    showReport(await api('completion/preview', {token}));
  } catch (error) {
    $('completion-message').textContent = '';
    showError(error);
    retry.hidden = error.status === 404;
  } finally {
    busy = false;
  }
}

retry.addEventListener('click', load);
description.addEventListener('input', () => description.setCustomValidity(''));
form.addEventListener('submit', async event => {
  event.preventDefault();
  if (busy) return;
  const note = description.value.trim();
  if (!note) {
    description.setCustomValidity('请填写现场情况和维修结果。');
    description.reportValidity();
    return;
  }
  busy = submit.disabled = true;
  version += 1;
  errorMessage.hidden = true;
  try {
    showReport(await api('completion/submit', {token, description: note}));
  } catch (error) {
    showError(error);
    if (error.status === 404 || error.status === 409) form.hidden = true;
  } finally {
    busy = submit.disabled = false;
  }
});

$('completion-response').addEventListener('input', event => event.target.setCustomValidity?.(''));
$('completion-response').addEventListener('submit', async event => {
  event.preventDefault();
  if (busy) return;
  const fields = new FormData(event.target);
  const note = fields.get('note')?.trim();
  const choice = fields.get('choice');
  if (choice === 'disputed' && !note) {
    const input = event.target.elements.note;
    input.setCustomValidity('请填写需要复核的情况。');
    input.reportValidity();
    return;
  }
  const button = event.submitter || event.target.querySelector('button');
  busy = button.disabled = true;
  version += 1;
  errorMessage.hidden = true;
  try {
    showReport(await api('completion/respond', {token, choice, note}));
  } catch (error) {
    showError(error);
  } finally {
    busy = button.disabled = false;
  }
});

async function refreshVerdict() {
  if (!submitted || settled || busy || refreshing || document.hidden) return;
  refreshing = true;
  const currentVersion = version;
  try {
    const report = await api('completion/preview', {token});
    if (!busy && currentVersion === version) showReport(report);
  } catch (error) {
    if (error.status === 404) {
      submitted = false;
      $('completion-response').replaceChildren();
      showError(error);
    }
  } finally { refreshing = false; }
}
window.addEventListener('focus', refreshVerdict);
window.setInterval(refreshVerdict, 4000);
void load();
