// The plan is a schematic location picker; it does not describe a surveyed unit.
const rooms = [
  {name: '卧室', x: 149, y: 145, floor: 'M32 31H236V178H32Z'},
  {name: '厨房', x: 439, y: 120, floor: 'M356 31H528V151H356Z'},
  {name: '卫生间', x: 115, y: 263, floor: 'M32 180H172V295H32Z'},
  {name: '客厅', x: 323, y: 228, floor: 'M238 31H354V153H528V295H174V180H238Z'},
  {name: '公共区域', x: 302, y: 327, floor: 'M17 302H544V350H17Z'}
];

export const drawing = `
<svg class="floor-drawing" viewBox="0 0 560 356" aria-hidden="true" focusable="false" fill="none">
  <defs>
    <pattern id="repair-plan-grid" width="14" height="14" patternUnits="userSpaceOnUse">
      <path d="M14 0H0V14" stroke="#b8d8fb" stroke-opacity=".13" stroke-width=".62"/>
    </pattern>
    <pattern id="repair-plan-tile" width="12" height="12" patternUnits="userSpaceOnUse">
      <rect width="12" height="12" fill="#416a96" fill-opacity=".24"/>
      <path d="M12 0H0V12" stroke="#8bb0d9" stroke-opacity=".48" stroke-width=".65"/>
    </pattern>
  </defs>
  <rect width="560" height="356" fill="url(#repair-plan-grid)"/>
  <path d="M17 302H544V350H17Z" fill="#38628e" fill-opacity=".28"/>
  <path d="M17 307H544m-527 38h527" stroke="#a8c9e7" stroke-width=".85" stroke-dasharray="4 3" opacity=".6"/>
  <path d="M32 32H528V295H32Z" fill="#426990" fill-opacity=".22"/>
  <path d="M32 180H172V295H32ZM356 31H528V151H356Z" fill="url(#repair-plan-tile)"/>
  ${rooms.map(room => '<path class="floor-zone" data-zone="'+room.name+'" d="'+room.floor+'"/>').join('')}
  <!-- Exterior and interior walls have real gaps for doors and glazing. -->
  <g class="floor-wall">
    <path d="M32 75V31H81m79 0h115m45 0h80m80 0h48v68m0 32v76m0 53v35H264m-42 0H32v-55m0-35v-66"/>
    <path d="M236 31v86m0 40v23h-60m-38 0H32m140 0v43m0 36v36"/>
    <path d="M356 31v67m0 36v17h64m42 0h66"/>
  </g>
  <g class="floor-glass">
    <path d="M81 28h79v6H81zM275 28h45v6h-45zM400 28h80v6h-80zM29 75h6v64h-6zM29 205h6v35h-6zM525 99h6v32h-6zM525 207h6v53h-6z"/>
    <path d="M81 31h79m-40-3v6m155-3h45m80 0h80m-40-3v6M32 75v64m-3-32h6m-3 98v35m496-141v32m0 76v53m-3-26h6"/>
  </g>
  <g class="floor-door">
    <path d="M236 117h-40a40 40 0 0 0 40 40M356 98h36a36 36 0 0 1-36 36M222 295v-42a42 42 0 0 1 42 42"/>
    <path d="M172 259h-36a36 36 0 0 1 36-36m248-72v-39a39 39 0 0 1 39 39"/>
    <path d="M138 180h38" stroke-dasharray="3 3"/>
  </g>
  <!-- Bed, wardrobe and low storage. -->
  <g class="floor-furniture">
    <rect x="48" y="42" width="92" height="78" rx="2"/>
    <path d="M48 51h92m-92 22h92m-92 5h92"/>
    <rect x="53" y="53" width="37" height="16" rx="3"/>
    <rect x="97" y="53" width="37" height="16" rx="3"/>
    <rect x="147" y="42" width="17" height="19" rx="1"/>
    <path d="M172 38h56v20h-56zM200 38v20m-28 0 28-20 28 20"/>
    <!-- Dining table and chairs. -->
    <rect x="258" y="63" width="66" height="35" rx="8"/>
    <path d="M265 62v-7h18v7m13 0v-7h18v7m-49 37v7h18v-7m13 0v7h18v-7"/>
    <!-- Worktop, hob, double sink and refrigerator. -->
    <path d="M363 38h157v66h-22V61H363zM497 61l23-23"/>
    <rect x="380" y="41" width="35" height="17" rx="2"/>
    <circle cx="390" cy="50" r="5"/><circle cx="405" cy="50" r="4"/>
    <rect x="441" y="41" width="32" height="16" rx="3"/>
    <path d="M457 42v14m-3-13v-4h6"/>
    <!-- Bathroom partition, basin and toilet. -->
    <path d="M38 186h50v45H38zM38 186l50 45m-50 0 50-45"/>
    <circle cx="62" cy="208" r="3"/>
    <path d="M113 186h27v9h-27zM116 195v6a11 11 0 0 0 22 0v-6"/>
    <rect x="42" y="259" width="17" height="27" rx="2"/>
    <ellipse cx="50" cy="272" rx="5" ry="8"/>
    <!-- Sofa and coffee table. -->
    <rect x="449" y="203" width="57" height="75" rx="5"/>
    <rect x="453" y="210" width="43" height="29" rx="3"/>
    <rect x="453" y="241" width="43" height="29" rx="3"/>
    <path d="M501 207v67"/>
    <ellipse cx="414" cy="243" rx="16" ry="23"/>
    <path d="M303 285h79v8h-79zm11-4h57"/>
    <path d="M186 190h25v44h-25zm0 7h25m-25 30h25"/>
  </g>
  <g class="floor-measure">
    <path d="M32 14h496m-496-4v10m204-10v10m120-10v10m172-10v10M13 31v264m-4-264h9m-9 149h9m-9 115h9"/>
    <path d="M30 16l4-4m200 4 4-4m116 4 4-4m168 4 4-4"/>
    <path d="M224 303h38m-19 14v-14m-4 4 4-4 4 4"/>
  </g>
</svg>`;

export function mountPlan(container, choose) {
  const section = document.createElement('div');
  section.className = 'repair-plan';
  section.innerHTML = `
    <div class="floor-legend">
      <span class="floor-unit"></span>
      <span class="floor-key"><i></i>报修位置</span>
    </div>
    <div class="floor-board" role="group" aria-label="选择报修位置">
      ${drawing}
      ${rooms.map(room => `<button type="button" class="floor-button" data-location="${room.name}"
        style="--room-x:${room.x / 560 * 100}%;--room-y:${room.y / 356 * 100}%" aria-pressed="false">
        <span>${room.name}</span></button>`).join('')}
    </div>
    <div class="floor-note">
      <span>户型位置示意，可在消息中填写其他位置。</span>
      <button type="button" class="floor-clear" hidden>清除位置</button>
    </div>`;
  container.replaceChildren(section);

  const buttons = [...section.querySelectorAll('.floor-button')];
  const zones = [...section.querySelectorAll('.floor-zone')];
  const clear = section.querySelector('.floor-clear');
  const unit = section.querySelector('.floor-unit');
  let selected = '';

  function setLocation(location = '') {
    selected = String(location || '');
    buttons.forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.location === selected));
    });
    zones.forEach(zone => zone.classList.toggle('selected', zone.dataset.zone === selected));
    clear.hidden = !selected;
  }

  buttons.forEach(button => button.addEventListener('click', () => {
    choose(button.dataset.location === selected ? '' : button.dataset.location);
  }));
  section.querySelector('.floor-drawing').addEventListener('click', event => {
    const zone = event.target.closest('[data-zone]');
    if (zone) choose(zone.dataset.zone === selected ? '' : zone.dataset.zone);
  });
  clear.addEventListener('click', () => {
    const previous = buttons.find(button => button.dataset.location === selected);
    choose('');
    (previous || buttons[0]).focus();
  });

  function setResident(resident) {
    unit.textContent = resident?.location || '住户位置';
  }
  setResident(null);
  return {setLocation, setResident};
}
