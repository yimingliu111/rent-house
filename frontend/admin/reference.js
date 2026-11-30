import {api, escapeText as e} from '../api.js';
import {categories} from '../tickets.js';

const $ = id => document.getElementById(id);
const titles = {
  assets: '家电台账与保修表', manual: '排查与费用归属手册',
  roster: '合作师傅技能与排班表', samples: '模拟报修样例'
};
const code = value => '<span class="ref-code">' + e(value) + '</span>';
const note = value => '<small>' + e(value) + '</small>';
const blank = text => '<p class="ref-empty">' + e(text) + '</p>';

function table(headers, rows) {
  return '<table class="ref-table"><thead><tr>' + headers.map(h => '<th scope="col">' + e(h) + '</th>').join('') +
    '</tr></thead><tbody>' + rows.map(row => '<tr>' + row.map((value, i) =>
      '<td data-label="' + e(headers[i]) + '">' + value + '</td>').join('') + '</tr>').join('') + '</tbody></table>';
}

function assets(data) {
  const room = $('ref-room').value, warranty = $('ref-warranty').value;
  const rows = data.devices.filter(d => (!room || room === d.room) && (!warranty || warranty === d.warranty))
    .sort((a, b) => a.id.localeCompare(b.id));
  const body = rows.length ? table(['房间 / 位置', '设备 / 编号', '型号', '保修', '维保记录'], rows.map(d => [
    e(d.room) + note(d.area), '<strong>' + e(d.name) + '</strong>' + note(d.id),
    '<a href="#manual" data-model="' + e(d.model) + '" aria-label="查看 ' + e(d.model) + ' 排查手册">' + code(d.model) + '</a>',
    '<span class="ref-state" data-state="' + (d.warranty === '在保' ? 'covered' : 'expired') + '">' +
      e(d.warranty) + '</span>' + note(d.warranty_until || '截止日待核'), e(d.service_record) + note(d.owner)
  ])) : blank('没有符合筛选条件的设备。可以切换房间或保修状态。');
  return [(room || data.rooms.length + ' 间模拟房源') + ' · ' + rows.length + ' 台设备 · 保修核对日 ' + data.as_of.slice(0, 10), body];
}

function manual(data) {
  const model = $('ref-model').value;
  const items = data.manuals.filter(m => !model || m.model === model);
  const guides = items.length ? table(['现象 / 条目', '适用型号', '排查与处置'], items.map(m => [
    '<strong>' + e(m.query) + '</strong>' + note(m.id), code(m.model), e(m.text)
  ])) : blank('此型号尚无专用排查条目，可交管家核实。');
  const rules = Object.entries(data.fee_rules);
  const fees = rules.map(([id, text]) => '<div><dt>' + code(id) + '</dt><dd>' + e(text) + '</dd></div>').join('');
  return [items.length + ' 条适用指引 · ' + rules.length + ' 项模拟费用规则', guides +
    '<h3 class="ref-subtitle">费用归属</h3><dl class="ref-rules">' + fees + '</dl>'];
}

function roster(data) {
  const day = $('ref-day').value;
  const body = table(['师傅 / 服务范围', '技能 / 班次', '当日剩余时段'], data.roster.map(w => {
    const primary = data.roster.find(p => p.id === w.backup_for);
    const slots = w.slots.filter(s => s.time.startsWith(day));
    const times = slots.map(s => {
      const clock = code(s.time.slice(11));
      if (s.state === 'booked') return '<button type="button" class="ref-slot booked" data-ticket="' + e(s.ticket_id) +
        '" aria-label="查看 ' + e(s.time + ' 的工单 ' + s.ticket_id) + '">' + clock + ' 已约</button>';
      return '<span class="ref-slot ' + e(s.state) + '">' + clock + (s.state === 'available' ? ' 可约' : ' 请假') + '</span>';
    }).join('');
    return ['<span><strong>' + e(w.name) + '</strong> · ' + (w.available ? '在岗' : '请假') + '</span>' + note(w.id + ' · ' + w.building),
      e(w.skill) + note(w.skills.map(s => categories[s] || s).join('、') + ' · ' + w.hours.join(' / ')) +
      (primary ? note(primary.name + '的备班') : ''), '<div class="ref-slots">' + (times || '当日班次已结束') + '</div>'];
  }));
  return [data.roster.length + ' 位合作师傅 · 今起三天 · 北京时间', body];
}

function samples(data) {
  const body = data.scenarios.map((s, i) => '<details class="ref-sample"' + (i === 0 ? ' open' : '') +
    '><summary><span>' + e(s.title) + '</span><small>' + e(s.room + ' · ' + s.clarity) + '</small></summary>' +
    '<div class="ref-sample-body"><p>' + e(s.setup) + '</p><h3>租客输入</h3><ol>' +
    s.turns.map(t => '<li>' + e(t) + '</li>').join('') + '</ol><h3>预期结果</h3><p>' + e(s.expected) + '</p></div></details>').join('');
  return [data.scenarios.length + ' 组样例 · 按顺序在对应房间试验', body];
}

function setOptions(select, values, first) {
  const choices = first ? [['', first], ...values.map(v => [v, v])] : values.map(v => [v, v]);
  if (select.options.length === choices.length && choices.every(([v], i) => select.options[i].value === v)) return;
  const previous = select.value;
  select.replaceChildren(...choices.map(([v, label]) => new Option(label, v)));
  if (choices.some(([v]) => previous === v)) select.value = previous;
}

export function mountReference() {
  let section = '', data, request = 0, lastMarkup = '', openingModel = false;
  function render() {
    if (!section) return;
    $('ref-title').textContent = titles[section];
    for (const [id, scope] of Object.entries({room: 'assets', warranty: 'assets', model: 'manual', day: 'roster'}))
      $('ref-' + id + '-label').hidden = section !== scope;
    $('ref-filters').hidden = !data || section === 'samples';
    if (!data) { $('ref-meta').textContent = '正在读取业务资料…'; return; }
    setOptions($('ref-room'), data.rooms, '全部房间');
    setOptions($('ref-model'), [...new Set([...data.devices, ...data.manuals].map(d => d.model))].sort(), '全部型号');
    // Keep today selectable even after its last shift.
    const dates = Array.from({length: 3}, (_, i) => {
      const day = new Date(data.as_of.slice(0, 10) + 'T00:00:00Z');
      day.setUTCDate(day.getUTCDate() + i);
      return day.toISOString().slice(0, 10);
    });
    setOptions($('ref-day'), dates);
    const [summary, body] = {assets, manual, roster, samples}[section](data);
    $('ref-meta').textContent = summary;
    if (body === lastMarkup) return;
    const previous = document.activeElement;
    const id = $('ref-content').contains(previous) && previous.dataset.ticket;
    $('ref-content').innerHTML = lastMarkup = body;
    if (id) [...$('ref-content').querySelectorAll('[data-ticket]')].find(b => b.dataset.ticket === id)?.focus({preventScroll: true});
  }

  function route() {
    const key = location.hash.slice(1);
    section = Object.hasOwn(titles, key) ? key : '';
    $('operations-view').hidden = Boolean(section);
    $('reference-view').hidden = !section;
    const nav = section ? 'nav-reference' : 'nav-work';
    for (const link of document.querySelectorAll('.desk-nav a, .ref-index a')) {
      if (link.id === nav || link.hash === '#' + section) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
    render();
    if (openingModel && section === 'manual') $('ref-title').focus();
    openingModel = false;
  }

  async function refresh() {
    if (!section) return;
    const current = ++request;
    $('ref-refresh').disabled = true;
    try {
      const result = await api('admin/reference');
      if (current !== request) return;
      data = result;
      $('ref-error').hidden = true;
      render();
    } catch (error) {
      if (current !== request) return;
      $('ref-error').textContent = error.message + (data ? ' 正显示上次读取的数据。' : ' 可以点击刷新资料重试。');
      $('ref-error').hidden = false;
      if (!data) $('ref-meta').textContent = '资料未载入';
    } finally { if (current === request) $('ref-refresh').disabled = false; }
  }

  $('ref-filters').addEventListener('change', render);
  $('ref-content').addEventListener('click', event => {
    const link = event.target.closest('a[data-model]');
    if (link && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
      $('ref-model').value = link.dataset.model;
      openingModel = true;
    }
  });
  return {route, refresh};
}
