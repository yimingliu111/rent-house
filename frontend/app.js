import {api, bindIdentity, verifyIdentity, escapeText as e} from './api.js';
import {icon} from './icons.js';
import {nextHandoff} from './handoff.js';
import {detailHTML, statuses} from './tickets.js';

export const $ = id => document.getElementById(id);

export function notice(message = '', reconnect = false) {
  $('notice').hidden = !message;
  $('notice').innerHTML = message ? '<span>' + e(message) + '</span>' +
    (reconnect ? '<button id="retry-load" type="button">重新连接</button>' : '') : '';
}

export function workspace(renderDashboard, refreshRelatedData) {
  const role = document.body.dataset.portal;
  const login = role === 'manager' ? '/admin/login/' + location.hash : '/resident/login/';
  let user, data, selected, receipt = '', detailMarkup = '', shareUrl = '', acting = false, request = 0, reload;
  document.querySelectorAll('[data-icon]').forEach(el => { el.innerHTML = icon(el.dataset.icon); });
  const now = new Date();
  $('desk-date').dateTime = now.toISOString();
  $('desk-date').textContent = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', month: 'long', day: 'numeric', weekday: 'long'
  }).format(now);

  function paintDetail() {
    if (!selected) return;
    const ticket = data?.tickets.find(t => t.id === selected);
    if (!ticket) { $('detail').close(); return; }
    const markup = detailHTML(ticket);
    if (markup === detailMarkup) return;
    const wasOpen = $('reopen-details')?.open;
    const objectionOpen = $('responsibility-objection')?.open;
    const previous = $('reopen-note');
    const cursor = previous && previous === document.activeElement ? [previous.selectionStart, previous.selectionEnd] : null;
    const drafts = [...$('detail-body').querySelectorAll('form[data-ticket-form][data-edited]')].map(form => ({
      id: form.id, reportId: form.dataset.reportId, fields: new FormData(form)
    }));
    const focused = $('detail-body').contains(document.activeElement) ? document.activeElement.id : '';
    detailMarkup = markup;
    $('detail-body').innerHTML = markup;
    const note = $('reopen-note');
    if (note) {
      note.value = previous?.value || '';
      $('reopen-details').open = Boolean(wasOpen || note.value);
      if (cursor) {
        note.focus({preventScroll: true});
        note.setSelectionRange(...cursor);
      }
    }
    for (const draft of drafts) {
      const form = $(draft.id);
      if (form && form.dataset.reportId === draft.reportId) {
        for (const [key, value] of draft.fields) form.elements.namedItem(key).value = value;
        form.dataset.edited = '';
      }
    }
    if ($('responsibility-objection')) $('responsibility-objection').open = Boolean(objectionOpen);
    $('operation-receipt').textContent = receipt;
    showCompletionLink();
    if (focused && focused !== 'reopen-note') $(focused)?.focus({preventScroll: true});
  }

  function showCompletionLink() {
    if (!$('completion-link')) {
      shareUrl = '';
      return;
    }
    $('completion-link').hidden = !shareUrl;
    $('completion-url').value = shareUrl;
    $('open-completion').href = shareUrl;
  }

  async function refresh() {
    if (!user) return;
    const attempt = ++request;
    try {
      const result = await api('dashboard');
      if (attempt !== request) return;
      data = result;
      renderDashboard(result);
      paintDetail();
    } catch (error) {
      if (attempt === request) throw error;
    }
  }

  async function refreshAfterSave(message) {
    try {
      await refresh();
      if (refreshRelatedData) await refreshRelatedData();
    }
    catch (error) { notice(message + '，工作台暂未刷新。' + error.message, true); }
  }

  async function openTicket(id) {
    try {
      // A slot read from the roster can refer to a booking made since the dashboard last refreshed.
      if (!data?.tickets.some(t => t.id === id)) await refresh();
      if (!data?.tickets.some(t => t.id === id)) { notice('当前工作台查不到这张工单。'); return; }
      selected = id;
      receipt = detailMarkup = shareUrl = '';
      $('detail-body').replaceChildren();
      paintDetail();
      if (!$('detail').open) $('detail').showModal();
    } catch (error) { notice(error.message, true); }
  }

  async function act(action, button, fields = {}) {
    if (acting || !selected) return;
    const ticketId = selected;
    const payload = {ticket_id: ticketId, action, ...fields};
    if (['record_accept', 'record_complete', 'share_completion'].includes(action)) {
      payload.worker_id = data.tickets.find(ticket => ticket.id === ticketId).worker_id || '';
    }
    acting = true;
    button.disabled = true;
    $('operation-error').textContent = '';
    try {
      const result = await api('tickets/action', payload);
      if (result.link) {
        if (selected !== ticketId || !$('completion-link')) return;
        shareUrl = new URL('/completion/#' + result.link.token, location.origin).href;
        showCompletionLink();
        $('copy-completion-status').textContent = '已生成链接。';
        $('completion-url').focus();
        $('completion-url').select();
        return;
      }
      const {ticket} = result;
      if (selected === ticketId && ticket?.id === ticketId) {
        if (action === 'set_responsibility' && Number($('responsibility-form')?.dataset.reportId) === fields.report_id) {
          delete $('responsibility-form').dataset.edited;
        }
        const next = nextHandoff(ticket);
        const messages = {
          set_responsibility: '管家复核结论已保存。',
          responsibility_response: fields.choice === 'disputed' ? '已提交管家复核。' : '已记录你认同初判。'
        };
        receipt = messages[action] || ((action === 'reopen' ? '返修已登记' : '操作已登记') + ' · ' +
            (statuses[ticket.status] || ticket.status) + ' · ' + next.recipient + '：' + next.action);
        data.tickets = data.tickets.map(row => row.id === ticketId ? ticket : row);
        renderDashboard(data);
        paintDetail();
        $('operation-receipt').textContent = receipt;
      }
      await refreshAfterSave('操作已登记');
    } catch (error) {
      if (selected === ticketId && $('operation-error')) $('operation-error').textContent = error.message;
    } finally { acting = false; button.disabled = false; }
  }

  $('detail-body').addEventListener('input', event => {
    event.target.setCustomValidity?.('');
    const form = event.target.closest('form[data-ticket-form]');
    if (form) form.dataset.edited = '';
  });
  $('detail-body').addEventListener('submit', event => {
    const form = event.target;
    if (form.dataset.ticketForm) {
      event.preventDefault();
      const fields = Object.fromEntries(new FormData(form));
      if (form.dataset.reportId) fields.report_id = Number(form.dataset.reportId);
      if (form.dataset.ticketForm === 'set_responsibility') {
        const unresolved = event.submitter?.hasAttribute('data-unresolved');
        fields.party = unresolved ? 'unclear' : '';
        fields.shares = unresolved ? {} : Object.fromEntries(
          [...form.querySelectorAll('input[type="number"]')].map(input => [input.name, Number(input.value)])
        );
      }
      void act(form.dataset.ticketForm, event.submitter || form.querySelector('button'), fields);
      return;
    }
    if (event.target.id !== 'reopen-form') return;
    event.preventDefault();
    const input = $('reopen-note'), note = input.value.trim();
    if (!note) {
      input.setCustomValidity('请填写仍需维修的具体情况。');
      input.reportValidity();
    } else void act('reopen', event.target.querySelector('[type="submit"]'), {note});
  });
  $('detail-body').addEventListener('click', async event => {
    if (!event.target.closest('#copy-completion')) return;
    const input = $('completion-url');
    const feedback = $('copy-completion-status');
    try {
      await navigator.clipboard.writeText(input.value);
      feedback.textContent = '链接已复制。';
    } catch {
      input.focus();
      input.select();
      feedback.textContent = '链接已选中，可直接复制。';
    }
  });
  document.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.dataset.ticket) {
      void openTicket(button.dataset.ticket);
    } else if (button.dataset.operation && button.dataset.operation !== 'reopen') {
      void act(button.dataset.operation, button);
    } else if (button.id === 'detail-close') $('detail').close();
    else if (button.id === 'retry-load') void start(reload);
  });
  $('detail').addEventListener('close', () => { selected = null; });
  $('logout').addEventListener('click', async () => {
    $('logout').disabled = true;
    try {
      await api('auth/logout', {});
      $('workspace').hidden = true;
      location.replace(login);
    } catch (error) {
      notice(error.message, true);
      $('logout').disabled = false;
    }
  });
  window.addEventListener('focus', () => {
    if (user) verifyIdentity().catch(error => notice(error.message, true));
  });
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });

  async function start(load) {
    reload = load;
    try {
      const result = await api('auth/session');
      if (result.user?.role !== role) { location.replace(login); return; }
      if (user && result.user.room !== user.room) { location.reload(); return; }
      user = result.user;
      bindIdentity(user);
      $('identity').textContent = [user.name, user.room].filter(Boolean).join(' · ');
      $('workspace').hidden = false;
      $('logout').hidden = false;
      notice();
      await load();
    } catch (error) { notice(error.message, true); }
  }
  return {start, refresh, refreshAfterSave, get data() { return data; }};
}
