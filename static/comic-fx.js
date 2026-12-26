/* ArthaPrism v2 — Pop-Art Comic FX Engine (zero backend coupling) */
(() => {
  'use strict';

  const SFX_WORDS = [
    { match: /evaluate|prism|verdict|audit/i, text: 'ZAP! VERDICT!', cls: 'red' },
    { match: /save|saved|goal|log/i, text: 'KA-CHING! ₹', cls: 'green' },
    { match: /optimize|cut|skip/i, text: 'POW! SAVED!', cls: 'cyan' },
    { match: /ask|send|synth|speak|listen/i, text: 'WHOOSH!', cls: '' },
    { match: /import|add/i, text: 'BAM! ADDED!', cls: 'green' },
  ];

  function spawnSfx(x, y, text, cls = '') {
    if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    const el = document.createElement('div');
    el.className = `comic-sfx-pop ${cls}`;
    el.textContent = text;
    el.style.left = `${Math.max(90, Math.min(window.innerWidth - 90, x))}px`;
    el.style.top = `${Math.max(70, Math.min(window.innerHeight - 60, y))}px`;
    el.style.setProperty('--rot', `${(Math.random() * 18 - 9).toFixed(1)}deg`);
    document.body.appendChild(el);
    setTimeout(() => el.remove(), 980);
  }

  function injectIssueBanner() {
    const main = document.querySelector('main.container');
    if (!main || document.getElementById('comicIssueBanner')) return;
    const banner = document.createElement('section');
    banner.id = 'comicIssueBanner';
    banner.className = 'comic-issue-banner';
    banner.innerHTML = `
      <div class="comic-issue-left">
        <div class="issue-stamp">ISSUE<br/>#03</div>
        <div>
          <div class="issue-headline">THE RUPEE GUARDIAN vs. IMPULSE VILLAIN!</div>
          <div class="issue-sub">Powered by Sarvam Prism Decisions · Every rupee saved levels up your shield</div>
        </div>
      </div>
      <div class="shield-hud">
        <div>
          <div class="shield-label" id="comicShieldLevel">SHIELD LVL 3</div>
          <div class="shield-rank" id="comicShieldRank">BUDGET VIGILANTE</div>
        </div>
        <div class="shield-meter"><i id="comicShieldFill" style="width:62%"></i></div>
      </div>
    `;
    main.prepend(banner);
  }

  function syncShieldHud() {
    const rateEl = document.getElementById('kpiRate');
    const savedEl = document.getElementById('kpiSaved');
    const lvlEl = document.getElementById('comicShieldLevel');
    const rankEl = document.getElementById('comicShieldRank');
    const fillEl = document.getElementById('comicShieldFill');
    if (!rateEl || !lvlEl) return;

    const rate = parseFloat(rateEl.textContent) || 0;
    const saved = parseInt((savedEl?.textContent || '0').replace(/[^\d]/g, ''), 10) || 0;
    const score = Math.min(100, Math.round(rate * 1.4 + Math.min(40, saved / 1200)));
    const level = Math.max(1, Math.min(10, Math.floor(score / 10) + 1));
    const ranks = [
      'ROOKIE SAVER', 'COIN WATCHER', 'BUDGET VIGILANTE', 'EMI SLAYER',
      'IMPULSE BUSTER', 'SIP KNIGHT', 'RUPEE GUARDIAN', 'VAULT CAPTAIN',
      'WEALTH TITAN', 'ULTIMATE ARTHA HERO',
    ];
    lvlEl.textContent = `SHIELD LVL ${level}`;
    rankEl.textContent = ranks[Math.min(ranks.length - 1, level - 1)];
    fillEl.style.width = `${Math.max(12, score)}%`;
  }

  function wireComicInteractions() {
    document.addEventListener('click', (e) => {
      const btn = e.target.closest('button, .btn');
      if (!btn || btn.classList.contains('nav-tab') || btn.id === 'themeToggleBtn') return;
      const label = `${btn.id} ${btn.textContent}`;
      const match = SFX_WORDS.find((w) => w.match.test(label));
      if (match) spawnSfx(e.clientX || window.innerWidth / 2, e.clientY || 180, match.text, match.cls);
    });

    const target = document.getElementById('kpiRate');
    if (target) {
      new MutationObserver(syncShieldHud).observe(target, { childList: true, characterData: true, subtree: true });
    }
    const savedTarget = document.getElementById('kpiSaved');
    if (savedTarget) {
      new MutationObserver(syncShieldHud).observe(savedTarget, { childList: true, characterData: true, subtree: true });
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    injectIssueBanner();
    syncShieldHud();
    wireComicInteractions();
  });
})();
