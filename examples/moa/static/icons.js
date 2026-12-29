"use strict";
// Original line icons on a 24px grid. Only fixed paths enter this SVG helper.
const glyph = {
  panel: 'M5 3.8h14a2 2 0 0 1 2 2v12.4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5.8a2 2 0 0 1 2-2ZM9 4v16',
  plus: 'M12 5v14M5 12h14', close: 'M6 6l12 12M6 18 18 6',
  search: 'M17.6 10.4a7.2 7.2 0 1 1-14.4 0 7.2 7.2 0 1 1 14.4 0Zm-2 5.2L21 21',
  library: 'M3 4v16m4-16v16m4-16v16m3.8-15.5L20 20',
  stack: 'M2 7l10-5 10 5-10 5L2 7Zm1 5 9 4.5 9-4.5M3 17l9 4.5 9-4.5',
  building: 'M2 21h20M4 21V4a1 1 0 0 1 1-1h9a1 1 0 0 1 1 1v17M15 10h5v11M8 7h.3M11 7h.3M8 11h.3m2.7 0h.3M8 15h.3m2.7 0h.3M9 21v-3h2v3',
  help: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM9.2 9a3 3 0 0 1 5.8 1c0 2-3 2.2-3 4m0 3h.01',
  chevron: 'm9 6 6 6-6 6', down: 'm6 9 6 6 6-6', switch: 'm8 8 4-4 4 4m0 8-4 4-4-4',
  up: 'M12 20V4m-7 7 7-7 7 7', downArrow: 'M12 4v16m-7-7 7 7 7-7',
  go: 'M6 18 18 6M7 6h11v11', right: 'M4 12h16m-6-6 6 6-6 6',
  refresh: 'M20 5v5h-5m5 0a8.3 8.3 0 0 0-15-3M4 19v-5h5m-5 0a8.3 8.3 0 0 0 15 3',
  more:'M5 12h.01M12 12h.01M19 12h.01',
  plane: 'm3 12 3 1 4-4-5-5 2-1 7 3 4-4c2-2 5 1 3 3l-4 4 3 8-2 1-5-6-4 4 1 4-2 1-2-4-5-3 2-2Z',
  sun: 'M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM12 2v3m0 14v3M2 12h3m14 0h3M5 5l2 2m10 10 2 2M5 19l2-2M17 7l2-2',
  home: 'm2 11 10-8 10 8M5 9v11h5v-6h4v6h5V9',
  laptop: 'M4 16V6a1.5 1.5 0 0 1 1.5-1.5h13A1.5 1.5 0 0 1 20 6v10M4 16h16l2 3a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1Z',
  receipt: 'M5 21V3l3 1.7L12 3l4 1.7L19 3v18l-3-1.6-4 1.6-4-1.6L5 21ZM9 9h6m-6 4h4',
  user: 'M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM4 21v-1A6 6 0 0 1 10 14h4a6 6 0 0 1 6 6v1',
  book: 'M12 6C9 4 5 4 2 5v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-3-1-7-1-10 1ZM12 6v14',
  file: 'M5 3h9l5 5v13H5ZM14 3v6h5M8.5 13h7m-7 3h5',
  lock: 'M5 10h14v11H5ZM8 10V7a4 4 0 0 1 8 0v3m-4 5v2',
  star: 'm12 2.5 3.1 6.2 6.8 1-4.9 4.8 1.2 6.8L12 18l-6.2 3.3 1.2-6.8-4.9-4.8 6.8-1Z',
  check:'m4 13 5 5L20 6', copy:'M9 9h12v12H9ZM5 15H3V3h12v2',
  chat: 'M20.5 11.5a8.6 8.6 0 0 1-9 8.5 10 10 0 0 1-3.7-.7l-5 1 1.4-4.5A8.9 8.9 0 1 1 20.5 11.5Z',
  pencil: 'M14 5H5v15h15v-9M9 16l.5-3.3L19 3l2.5 2.5-9.4 9.7Z',
  trash: 'M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15m-8 4v7m4-7v7',
  exit: 'M10 4H4v16h6m0-8h11m-5-5 5 5-5 5',
  stop: 'M6 6h12v12H6Z',
  like: 'M7 10H3v10h4ZM7 10l4-4V3a2.5 2.5 0 0 1 4 2v4h4a2 2 0 0 1 2 2l-1.5 7.4A2 2 0 0 1 17.5 20H7',
  pin: 'm15 3 6 6-3 1-4 5v4l-9-9h4l5-4ZM4 20l5.5-5.5',
};
function icon(name, cls='') {
  return '<svg aria-hidden="true" class="ico '+cls+'" viewBox="0 0 24 24" fill="'+(name==='stop'?'currentColor':'none')+'" stroke="currentColor" stroke-width="'+(name==='more'?3.4:1.75)+'" stroke-linecap="round" stroke-linejoin="round"><path d="'+(glyph[name]||'')+'"/></svg>';
}
document.querySelectorAll('[data-icon]').forEach(node=>{node.innerHTML=icon(node.dataset.icon);});
