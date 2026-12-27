/* AimLog 主题化下拉选择（渐进增强原生 <select>）。
 * 保留原 select 作为值/事件源；只替换视觉与弹出层，使所有筛选器/表单与整体视觉一致。
 * 由 界面.js 之前的脚本加载；自动接管后续 innerHTML 重新渲染出的 select。
 */
(function () {
  'use strict';

  const instances = new WeakMap();
  let uid = 0;
  let openState = null; // { inst, menu, active }
  const typeBuffer = { text: '', at: 0 };
  const SEARCH_THRESHOLD = 8; // 8 个及以上选项时显示筛选搜索框（项目列表通常有 10–30 项）
  let ignoreTriggerClicksUntil = 0;

  function optionText(opt) {
    return (opt.textContent || opt.label || '').replace(/\s+/g, ' ').trim();
  }

  function labelFor(select) {
    let text = select.getAttribute('aria-label') || '';
    if (!text && select.id) {
      const lab = document.querySelector(`label[for="${CSS.escape(select.id)}"]`);
      if (lab) text = lab.textContent.trim();
    }
    return text || '选择';
  }

  function updateLabel(inst) {
    const opt = inst.select.options[inst.select.selectedIndex];
    inst.label.textContent = opt ? optionText(opt) : '';
    inst.trigger.disabled = inst.select.disabled;
    inst.trigger.setAttribute('aria-label', `${labelFor(inst.select)}：${opt ? optionText(opt) : ''}`);
  }

  function enhanceSelect(select) {
    if (!(select instanceof HTMLSelectElement)) return null;
    if (select.multiple || select.size > 1) return null;
    if (instances.has(select) || select.dataset.aimSelectEnhanced === '1') return instances.get(select) || null;
    const isGame = select.id === 'game-filter';
    const rect = select.getBoundingClientRect();

    const wrap = document.createElement('div');
    wrap.className = 'sel' + (select.classList.contains('input') ? ' sel-input' : '') + (isGame ? ' sel-bare' : '');
    if (!isGame) {
      if (!select.closest('.field')) {
        const w = Math.ceil(rect.width || 0);
        if (w > 0) wrap.style.width = w + 'px';
      }
      if (select.style.maxWidth) wrap.style.maxWidth = select.style.maxWidth;
    }
    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(select);
    select.classList.add('sel-native');
    select.tabIndex = -1;
    select.setAttribute('aria-hidden', 'true');
    select.dataset.aimSelectEnhanced = '1';

    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = 'sel-trigger';
    trigger.setAttribute('aria-haspopup', 'listbox');
    trigger.setAttribute('aria-expanded', 'false');
    const label = document.createElement('span');
    label.className = 'sel-label';
    trigger.appendChild(label);
    if (!isGame) {
      const caret = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      caret.setAttribute('class', 'sel-caret');
      caret.setAttribute('width', '14'); caret.setAttribute('height', '14');
      caret.setAttribute('viewBox', '0 0 24 24'); caret.setAttribute('fill', 'none');
      caret.setAttribute('stroke', 'currentColor'); caret.setAttribute('stroke-width', '2');
      caret.setAttribute('aria-hidden', 'true');
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', 'm6 9 6 6 6-6');
      caret.appendChild(path);
      trigger.appendChild(caret);
    }
    wrap.appendChild(trigger);
    select._aimSelectTrigger = trigger;

    const inst = { select, wrap, trigger, label, id: ++uid };
    instances.set(select, inst);
    updateLabel(inst);

    trigger.addEventListener('click', (e) => {
      e.stopPropagation();
      if (inst.select.disabled) return;
      if (Date.now() < ignoreTriggerClicksUntil) return; // 键盘选中后浏览器可能补一个 Enter 激活 click，别把菜单又弹开
      if (openState && openState.inst === inst) closeMenu(true);
      else openMenu(inst);
    });
    trigger.addEventListener('keydown', (e) => {
      if (inst.select.disabled) return;
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        if (openState && openState.inst === inst) {
          if (e.key === 'Enter' || e.key === ' ') commitActive();
          else moveActive(e.key === 'ArrowDown' ? 1 : -1);
        } else {
          openMenu(inst, e.key === 'ArrowUp' ? -1 : 1);
        }
      } else if (e.key === 'Tab') {
        closeMenu(false);
      }
    });
    select.addEventListener('change', () => updateLabel(inst));
    return inst;
  }

  function buildMenu(inst) {
    const menu = document.createElement('div');
    menu.className = 'sel-menu';
    menu.id = `sel-menu-${inst.id}`;
    menu.setAttribute('role', 'presentation');
    const optionsCount = inst.select.options.length;
    const searchable = optionsCount >= SEARCH_THRESHOLD;
    const list = document.createElement('div');
    list.className = 'sel-options';
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', labelFor(inst.select));
    list.id = `sel-list-${inst.id}`;
    inst.select.setAttribute('aria-hidden', 'true');
    inst.trigger.setAttribute('aria-controls', list.id);
    let search = null;
    let empty = null;
    if (searchable) {
      const box = document.createElement('div');
      box.className = 'sel-search-box';
      search = document.createElement('input');
      search.type = 'search';
      search.className = 'sel-search';
      const label = labelFor(inst.select);
      search.placeholder = /项目|project/i.test(`${label} ${inst.select.id}`) ? '搜索项目…' : '搜索选项…';
      search.setAttribute('aria-label', search.placeholder.replace('…', ''));
      search.setAttribute('role', 'combobox');
      search.setAttribute('aria-autocomplete', 'list');
      search.setAttribute('aria-controls', list.id);
      search.setAttribute('aria-expanded', 'true');
      search.autocomplete = 'off';
      search.spellcheck = false;
      box.appendChild(search);
      menu.appendChild(box);
    }
    const allItems = [];
    Array.from(inst.select.options).forEach((opt, index) => {
      const item = document.createElement('button');
      item.type = 'button';
      item.className = 'sel-option' + (index === inst.select.selectedIndex ? ' selected' : '');
      item.setAttribute('role', 'option');
      item.id = `sel-opt-${inst.id}-${index}`;
      item.setAttribute('aria-selected', index === inst.select.selectedIndex ? 'true' : 'false');
      item.dataset.index = String(index);
      item.dataset.search = optionText(opt).toLowerCase();
      if (opt.disabled) item.disabled = true;
      const text = document.createElement('span');
      text.className = 'sel-option-text';
      text.textContent = optionText(opt);
      item.title = optionText(opt);
      item.appendChild(text);
      const check = document.createElement('span');
      check.className = 'sel-option-check';
      check.setAttribute('aria-hidden', 'true');
      check.textContent = '✓';
      item.appendChild(check);
      item.addEventListener('mousemove', () => {
        if (!openState) return;
        const visibleIndex = openState.items.indexOf(item);
        if (visibleIndex >= 0) setActive(visibleIndex, false);
      });
      item.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        choose(index);
      });
      list.appendChild(item);
      allItems.push(item);
    });
    menu.appendChild(list);
    if (searchable) {
      empty = document.createElement('div');
      empty.className = 'sel-empty';
      empty.textContent = '没有匹配的项目';
      empty.hidden = true;
      menu.appendChild(empty);
    }
    return { menu, list, search, empty, allItems, searchable };
  }

  function positionMenu(inst, menu) {
    const rect = inst.trigger.getBoundingClientRect();
    const vw = window.innerWidth, vh = window.innerHeight;
    menu.style.minWidth = Math.max(rect.width, inst.select.id === 'game-filter' ? 196 : 0) + 'px';
    menu.style.maxWidth = Math.max(160, Math.min(Math.max(rect.width, 420), vw - 16)) + 'px';
    const mw = menu.offsetWidth, mh = menu.offsetHeight;
    let left = rect.left;
    if (left + mw > vw - 8) left = vw - mw - 8;
    left = Math.max(8, left);
    let top = rect.bottom + 6;
    if (top + mh > vh - 8 && rect.top - mh - 6 >= 8) top = rect.top - mh - 6;
    else if (top + mh > vh - 8) top = Math.max(8, vh - mh - 8);
    menu.style.left = left + 'px';
    menu.style.top = top + 'px';
  }

  function openMenu(inst, startDirection = 0) {
    closeMenu(false);
    const { menu, list, search, empty, allItems } = buildMenu(inst);
    document.body.appendChild(menu);
    inst.trigger.setAttribute('aria-expanded', 'true');
    inst.trigger.setAttribute('aria-controls', list.id);
    const items = allItems;
    const selected = Math.max(0, inst.select.selectedIndex);
    let active = selected;
    if (startDirection < 0) {
      for (let i = selected - 1; i >= 0; i--) if (!items[i].disabled) { active = i; break; }
    } else if (startDirection > 0) {
      for (let i = selected + 1; i < items.length; i++) if (!items[i].disabled) { active = i; break; }
    }
    openState = { inst, menu, list, search, empty, allItems, active, items };
    setActive(active, true);
    positionMenu(inst, menu);
    if (search) {
      search.addEventListener('input', () => applySearchFilter());
      try { search.focus({ preventScroll: true }); } catch (e) { search.focus(); }
    }
  }

  function applySearchFilter() {
    if (!openState || !openState.search) return;
    const { inst, allItems, search, empty, menu } = openState;
    const tokens = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const visible = allItems.filter((it) => {
      const hay = it.dataset.search || '';
      return tokens.every((q) => hay.includes(q));
    });
    const visibleSet = new Set(visible);
    allItems.forEach((it) => { it.hidden = !visibleSet.has(it); });
    openState.items = visible;
    if (empty) empty.hidden = visible.length > 0;
    if (!visible.length) {
      setActive(-1, false);
      positionMenu(inst, menu);
      return;
    }
    let index = visible.findIndex((it) => Number(it.dataset.index) === inst.select.selectedIndex);
    if (index < 0) index = 0;
    setActive(index, true);
    positionMenu(inst, menu);
  }

  function setActive(index, scroll) {
    if (!openState) return;
    const { items, list, search, inst } = openState;
    if (!items.length) {
      openState.active = -1;
      inst.trigger.removeAttribute('aria-activedescendant');
      list.removeAttribute('aria-activedescendant');
      if (search) search.removeAttribute('aria-activedescendant');
      return;
    }
    if (index < 0 || index >= items.length) index = Math.max(0, Math.min(items.length - 1, index));
    let guard = 0;
    while (items[index] && items[index].disabled && guard < items.length) { index = (index + 1) % items.length; guard++; }
    openState.active = index;
    items.forEach((it, i) => it.classList.toggle('active', i === index));
    if (items[index]) {
      inst.trigger.setAttribute('aria-activedescendant', items[index].id);
      list.setAttribute('aria-activedescendant', items[index].id);
      if (search) search.setAttribute('aria-activedescendant', items[index].id);
      if (scroll) items[index].scrollIntoView({ block: 'nearest' });
    }
  }

  function moveActive(delta) {
    if (!openState) return;
    const n = openState.items.length;
    if (!n) return;
    let i = openState.active;
    for (let step = 0; step < n; step++) {
      i = (i + delta + n) % n;
      if (!openState.items[i].disabled) { setActive(i, true); return; }
    }
  }

  function commitActive() {
    if (!openState) return;
    const item = openState.items[openState.active];
    if (item && !item.disabled) choose(Number(item.dataset.index));
  }

  function choose(index) {
    if (!openState) return;
    const { inst } = openState;
    const select = inst.select;
    const opt = select.options[index];
    closeMenu(false);
    if (!opt || opt.disabled) return;
    const changed = select.selectedIndex !== index;
    select.selectedIndex = index;
    updateLabel(inst);
    // 关键：选中后不能立刻把焦点挪回 trigger。否则在搜索框里按 Enter 时，
    // 同一次按键的默认激活会落到 trigger 上，把刚关掉的菜单又打开。
    ignoreTriggerClicksUntil = Date.now() + 250;
    const trigger = inst.trigger;
    if (changed) select.dispatchEvent(new Event('change', { bubbles: true }));
    else select.dispatchEvent(new Event('aimchange', { bubbles: true }));
    setTimeout(() => {
      try { if (trigger.isConnected) trigger.focus({ preventScroll: true }); } catch (e) { /* 页面重渲染后旧 trigger 可能已移除 */ }
    }, 0);
  }

  function closeMenu(refocus) {
    if (!openState) return;
    const { inst, menu } = openState;
    openState = null;
    inst.trigger.setAttribute('aria-expanded', 'false');
    inst.trigger.removeAttribute('aria-activedescendant');
    if (menu && menu.parentNode) menu.parentNode.removeChild(menu);
    if (refocus) {
      try { inst.trigger.focus({ preventScroll: true }); } catch (e) { inst.trigger.focus(); }
    }
  }

  document.addEventListener('keydown', (e) => {
    if (!openState) return;
    const k = e.key;
    if (e.isComposing || e.keyCode === 229) return; // 中文输入法选词时的 Enter 不当作选择
    const inSearch = !!(openState.search && e.target === openState.search);
    if (k === 'Escape') {
      e.preventDefault(); e.stopImmediatePropagation();
      closeMenu(true);
    } else if (k === 'ArrowDown') {
      e.preventDefault(); e.stopImmediatePropagation(); moveActive(1);
    } else if (k === 'ArrowUp') {
      e.preventDefault(); e.stopImmediatePropagation(); moveActive(-1);
    } else if (!inSearch && k === 'Home') {
      e.preventDefault(); e.stopImmediatePropagation(); setActive(0, true);
    } else if (!inSearch && k === 'End') {
      e.preventDefault(); e.stopImmediatePropagation(); setActive(openState.items.length - 1, true);
    } else if (k === 'Enter') {
      e.preventDefault(); e.stopImmediatePropagation(); commitActive();
    } else if (!inSearch && k === ' ') {
      e.preventDefault(); e.stopImmediatePropagation(); commitActive();
    } else if (k === 'Tab') {
      closeMenu(inSearch);
    } else if (!inSearch && k.length === 1 && !e.ctrlKey && !e.altKey && !e.metaKey) {
      const now = Date.now();
      if (now - typeBuffer.at > 700) typeBuffer.text = '';
      typeBuffer.text += k.toLowerCase();
      typeBuffer.at = now;
      const items = openState.items;
      let start = openState.active;
      for (let step = 1; step <= items.length; step++) {
        const i = (start + step) % items.length;
        if (items[i].textContent.trim().toLowerCase().startsWith(typeBuffer.text)) { setActive(i, true); break; }
      }
      e.preventDefault(); e.stopImmediatePropagation();
    }
  }, true);

  // 捕获阶段判断外部点击；在我们自己的 trigger / menu 内不关闭。
  document.addEventListener('pointerdown', (e) => {
    if (!openState) return;
    const t = e.target;
    if (openState.menu.contains(t) || openState.inst.trigger.contains(t)) return;
    closeMenu(false);
  }, true);

  window.addEventListener('scroll', (e) => {
    // 下拉内部（选项列表/搜索框）的滚动不要关闭菜单；只有页面滚动才关闭。
    if (openState && !(e.target instanceof Node && openState.menu.contains(e.target))) closeMenu(false);
  }, true);
  window.addEventListener('resize', () => { if (openState) closeMenu(false); });

  // 点击 <label for=select> 时也唤出自定义下拉，而不是聚焦到隐藏的原生控件。
  document.addEventListener('click', (e) => {
    const lab = e.target.closest ? e.target.closest('label[for]') : null;
    if (!lab) return;
    const target = document.getElementById(lab.htmlFor);
    if (target && target._aimSelectTrigger) {
      e.preventDefault();
      target._aimSelectTrigger.focus({ preventScroll: true });
      target._aimSelectTrigger.click();
    }
  });

  function enhanceAll(root = document) {
    if (root instanceof HTMLSelectElement) { enhanceSelect(root); return; }
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll('select').forEach(enhanceSelect);
  }

  function sync(select) {
    const inst = select && instances.get(select);
    if (inst) updateLabel(inst);
  }

  function syncAll(root = document) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll('select').forEach(sync);
  }

  function bind() {
    enhanceAll(document);
    const obs = new MutationObserver((records) => {
      for (const rec of records) {
        for (const n of rec.addedNodes) {
          if (n.nodeType === 1) {
            if (n.matches && n.matches('select')) enhanceSelect(n);
            else if (n.querySelectorAll) n.querySelectorAll('select').forEach(enhanceSelect);
          }
        }
      }
    });
    obs.observe(document.body, { childList: true, subtree: true });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();

  window.AimSelect = { enhanceAll, sync, syncAll, close: () => closeMenu(false) };
})();
