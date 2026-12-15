(function () {
  try {
    var theme = localStorage.getItem('cios-theme');
    if (theme !== 'light' && theme !== 'dark' && theme !== 'system') theme = 'system';
    var palette = localStorage.getItem('cios-palette');
    if (palette !== 'nordic-slate' && palette !== 'blue-slate' && palette !== 'cobalt-orange' && palette !== 'classic') {
      palette = 'cobalt-orange';
    }
    var resolved = theme === 'system'
      ? (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
      : theme;
    var bg = {
      'nordic-slate': { light: '#F8FAFC', dark: '#090D16' },
      'blue-slate': { light: '#F5F8FC', dark: '#0B1220' },
      'cobalt-orange': { light: '#F6F8FC', dark: '#0A1222' },
      classic: { light: '#F8FAFC', dark: '#0B1120' },
    }[palette][resolved];
    var el = document.documentElement;
    el.setAttribute('data-palette', palette);
    el.setAttribute('data-theme', resolved);
    if (resolved === 'dark') el.classList.add('theme-dark'); else el.classList.remove('theme-dark');
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', bg);
  } catch (e) { /* storage unavailable: fall back to :root (Cobalt Orange Light) defaults */ }
})();
