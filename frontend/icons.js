// Local outline icons. User content never enters the icon markup.
const paths = {
  resident: '<path d="M3 11.5 12 4l9 7.5M5 10v10h14V10M10 20v-6h4v6"/>',
  manager:
      '<rect x="3" y="6" width="18" height="14" rx="2"/><path d="M8 6V4h8v2M3 12a22 22 0 0 0 18 0m-11 1h4"/>',
  tickets: '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 8h6m-6 4h6m-6 4h3"/>',
  broadcast: '<path d="m3 11 13-5v13L3 14zM5 15l2 5h3l-2-4m11-6 2-1m-2 5 2 1"/>',
  trace: '<path d="m8 7-5 5 5 5m8-10 5 5-5 5m-3-13-2 16"/>',
  send: '<path d="M5 12h14m-6-6 6 6-6 6"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  more: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  arrow: '<path d="m9 6 6 6-6 6"/>',
  refresh: '<path d="M20 10a8 8 0 1 0-2 8m2-14v6h-6"/>',
  search: '<circle cx="10" cy="10" r="6.5"/><path d="m15 15 5 5"/>',
  pin: '<path d="M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 1 1 14 0Z"/><circle cx="12" cy="10" r="2"/>',
  link: '<path d="M8 16 18 6m-7 0h7v7"/>'
};
export function icon(key) {
  return '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' +
      (paths[key] || '') + '</svg>';
}
