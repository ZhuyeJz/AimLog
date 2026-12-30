'use strict';

function formatBytes(n) {
  if (!Number.isFinite(Number(n))) return '—';
  const mb = Number(n) / 1048576;
  return mb >= 100 ? `${mb.toFixed(1)} MB` : `${mb.toFixed(1)} MB`;
}

async function loadRelease() {
  try {
    const res = await fetch('版本清单.json', { cache: 'no-store' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const m = await res.json();
    document.querySelectorAll('[data-download]').forEach(a => { a.href = m.download_path || a.getAttribute('href'); });
    document.querySelectorAll('[data-release="version"]').forEach(el => { el.textContent = 'v' + m.version; });
    document.querySelectorAll('[data-release="date"]').forEach(el => { el.textContent = m.released_at; });
    document.querySelectorAll('[data-release="size"]').forEach(el => { el.textContent = formatBytes(m.size); });
    document.querySelectorAll('[data-release="sha256"]').forEach(el => { el.textContent = m.sha256; el.title = m.sha256; });
    const hero = document.getElementById('hero-release');
    if (hero) hero.textContent = `最新版本 ${m.version} · ${m.released_at} · ${formatBytes(m.size)} · Windows 10 / 11 x64`;
  } catch (err) {
    const hero = document.getElementById('hero-release');
    if (hero) hero.textContent = '当前版本 0.6.13 · Windows 10 / 11 x64（版本清单读取失败，请刷新重试）';
  }
}

document.getElementById('copy-sha')?.addEventListener('click', async (e) => {
  const text = document.querySelector('[data-release="sha256"]')?.textContent?.trim() || '';
  if (!text || text.includes('读取')) return;
  try {
    await navigator.clipboard.writeText(text);
  } catch (err) {
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch (err2) {}
    ta.remove();
  }
  const btn = e.currentTarget;
  const old = btn.textContent;
  btn.textContent = '已复制';
  setTimeout(() => { btn.textContent = old; }, 1600);
});

// Highlight the section currently being read without making the nav jumpy.
const navLinks = Array.from(document.querySelectorAll('.site-nav a[href^="#"]'));
const navObs = new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    navLinks.forEach(a => a.classList.toggle('active', a.getAttribute('href') === '#' + entry.target.id));
  }
}, { rootMargin: '-20% 0px -65% 0px' });
['features', 'architecture', 'screens', 'keep', 'download', 'faq'].forEach(id => { const el = document.getElementById(id); if (el) navObs.observe(el); });

loadRelease();
