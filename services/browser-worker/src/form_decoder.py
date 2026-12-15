"""Semantic DOM form perception, safe field resolution, and native fill execution.

Ported from CIOS V2 (`ai/form_decoder.py` + `core/field_resolver.py`) for CIOS V3:
- Bounded JS extraction (<=400 fields, <=80 buttons, <=4 KB body text)
- Shadow-DOM + same-origin iframe traversal + cross-origin OOPIF count
- WAI-ARIA radiogroup / checkbox / combobox + hidden file input support
- React/Vue/Angular native prototype value setter (`FILL_JS`)
- Never logs field values (always `[REDACTED]`)
"""
from __future__ import annotations

import base64
import difflib
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

MAX_SNAPSHOT_FIELDS = 400
MAX_SNAPSHOT_BUTTONS = 80
MAX_BODY_TEXT_CHARS = 4000

CAPTCHA_VISIBLE_JS = r"""
(() => {
  try {
    const captchaSel = 'iframe[src*="recaptcha"], iframe[src*="hcaptcha"],'
      + ' .cf-turnstile, iframe[title*="challenge"], iframe[src*="challenge"]';
    return Array.from(document.querySelectorAll(captchaSel)).some((el) => {
      if (window.top !== window.self && (window.innerWidth <= 0 || window.innerHeight <= 0)) return false;
      const src = String(el.getAttribute('src') || '');
      if (/size=invisible/i.test(src)) return false;
      const st = window.getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return st.display !== 'none' && st.visibility !== 'hidden' && r.width > 0 && r.height > 0;
    });
  } catch (e) {
    return false;
  }
})()
"""

EXTRACTOR_JS = r"""
(() => {
  const cap = (s, n) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const ancestorsVisible = (node) => {
    let cur = node;
    while (cur && cur !== document.documentElement) {
      if (cur.nodeType === 1) {
        const pst = window.getComputedStyle(cur);
        if (pst.display === 'none' || pst.visibility === 'hidden') return false;
      }
      cur = cur.parentElement || (cur.getRootNode && cur.getRootNode().host) || null;
    }
    return true;
  };
  const buttonGroupOptions = (el) => {
    if (el.tagName !== 'INPUT' || (el.type !== 'checkbox' && el.type !== 'radio')) return null;
    const st = window.getComputedStyle(el);
    if (st.display !== 'none') return null;
    const box = el.parentElement;
    if (!box || !el.isConnected || el.disabled || el.closest('[inert]') || !ancestorsVisible(box)) return null;
    if (box.querySelectorAll('input, select, textarea').length !== 1) return null;
    const btns = Array.from(box.querySelectorAll('button, [role="button"]')).filter((b) => {
      const r = b.getBoundingClientRect();
      const bst = window.getComputedStyle(b);
      return r.width > 0 && r.height > 0 && bst.display !== 'none' && bst.visibility !== 'hidden';
    });
    if (btns.length < 2 || btns.length > 5) return null;
    const labels = btns.map((b) => cap(b.innerText || b.textContent, 40)).filter(Boolean);
    return labels.length === btns.length && labels.every((t) => t.length <= 25) ? labels : null;
  };
  const isVisible = (el) => {
    const st = window.getComputedStyle(el);
    if (el.tagName === 'INPUT' && el.type === 'file') {
      if (window.top !== window.self && (window.innerWidth <= 0 || window.innerHeight <= 0)) return false;
      if (!el.isConnected || el.disabled || el.closest('[inert]')) return false;
      return ancestorsVisible(el.parentElement);
    }
    if (buttonGroupOptions(el)) return true;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    if (st.visibility === 'hidden' || st.display === 'none') return false;
    if (el.tagName === 'INPUT' && (el.type === 'radio' || el.type === 'checkbox')) {
      return el.isConnected && !el.disabled && !el.closest('[inert]') && ancestorsVisible(el.parentElement);
    }
    const op = parseFloat(st.opacity || '1');
    return !(op < 0.02);
  };
  const cssEsc = (v) => (window.CSS && CSS.escape ? CSS.escape(v) : String(v).replace(/"/g, ''));
  const rectOf = (el) => {
    const r = el.getBoundingClientRect();
    return {
      x: Math.round(r.x), y: Math.round(r.y),
      w: Math.round(r.width), h: Math.round(r.height),
    };
  };
  const cleanLabelText = (node) => {
    if (!node) return '';
    const clone = node.cloneNode(true);
    clone.querySelectorAll('select, input, textarea, script, style').forEach((n) => n.remove());
    return cap(clone.textContent, 160);
  };
  const labelText = (el, root) => {
    const doc = root.ownerDocument || document;
    if (el.id) {
      try {
        const lab = (root.querySelector ? root.querySelector('label[for="' + cssEsc(el.id) + '"]') : null)
          || doc.querySelector('label[for="' + cssEsc(el.id) + '"]');
        if (lab) {
          const t = cleanLabelText(lab);
          if (t) return t;
        }
      } catch (e) {}
    }
    const parent = el.closest('label');
    if (parent) {
      const t = cleanLabelText(parent);
      if (t) return t;
    }
    const aria = el.getAttribute('aria-label');
    if (aria && aria.trim()) return cap(aria, 160);
    const lby = el.getAttribute('aria-labelledby');
    if (lby) {
      const text = lby.split(' ').filter(Boolean).map((id) => (doc.getElementById(id)?.textContent || '')).join(' ').trim();
      if (text) return cap(text, 160);
    }
    const box = el.closest('fieldset, .field, .form-group, .application-question, li, [role="group"]');
    if (box && box.querySelectorAll('input, select, textarea').length <= 3) {
      const q = Array.from(box.querySelectorAll('legend, label, .application-label, [data-qa*="label"]')).find((node) => !node.contains(el) && node.textContent && node.textContent.trim());
      if (q) return cap(q.textContent, 160);
    }
    let cur = el.parentElement;
    for (let i = 0; i < 4 && cur; i += 1, cur = cur.parentElement) {
      if (cur.querySelectorAll('input, select, textarea').length <= 2) {
        const q = Array.from(cur.querySelectorAll(':scope > label, :scope > legend, :scope > .application-label')).find((node) => !node.contains(el) && node.textContent && node.textContent.trim());
        if (q) return cap(q.textContent, 160);
      }
    }
    return cap(el.getAttribute('placeholder') || el.getAttribute('name') || '', 160);
  };
  const radioGroupLabel = (el, root) => {
    const doc = root.ownerDocument || document;
    const fs = el.closest('fieldset');
    if (fs) {
      const leg = fs.querySelector('legend');
      if (leg && leg.textContent && leg.textContent.trim()) return cap(leg.textContent, 160);
    }
    const rg = el.closest('fieldset, [role="radiogroup"], [role="group"], .application-question, li, [data-qa]');
    if (rg) {
      const aria = rg.getAttribute('aria-label');
      if (aria && aria.trim()) return cap(aria, 160);
      const lby = rg.getAttribute('aria-labelledby');
      if (lby) {
        const t = lby.split(' ').filter(Boolean).map((id) => (doc.getElementById(id)?.textContent || '')).join(' ').trim();
        if (t) return cap(t, 160);
      }
      const q = Array.from(rg.querySelectorAll('legend, .application-label, [data-qa*="label"], :scope > label, label')).find((node) => !node.contains(el) && node.textContent && node.textContent.trim());
      if (q) return cap(q.textContent, 160);
    }
    return '';
  };
  const fieldSection = (el, root) => {
    const body = (root.ownerDocument && root.ownerDocument.body) || document.body;
    let cur = el.parentElement;
    for (let i = 0; i < 6 && cur && cur !== body; i += 1, cur = cur.parentElement) {
      if (cur.matches && cur.matches('fieldset, section, [role="region"], .application-section, .field-group')) {
        const h = cur.querySelector('legend, h1, h2, h3, h4, h5, .section-title, [data-qa*="section"]');
        if (h && !h.contains(el) && h.textContent && h.textContent.trim()) return cap(h.textContent, 120);
      }
      const prev = cur.previousElementSibling;
      if (prev && prev.matches && prev.matches('h1, h2, h3, h4, .section-title')) {
        if (prev.textContent && prev.textContent.trim()) return cap(prev.textContent, 120);
      }
    }
    return '';
  };
  const fields = [];
  const seen = new Set();
  const collectFieldsFromRoot = (root, frameTag) => {
    if (!root || fields.length >= 400) return;
    root.querySelectorAll('input, select, textarea').forEach((el) => {
      if (seen.has(el) || fields.length >= 400) return;
      seen.add(el);
      const tag = el.tagName.toLowerCase();
      const type = (el.getAttribute('type') || (tag === 'input' ? 'text' : tag)).toLowerCase();
      if (type === 'hidden' || type === 'search') return;
      if (el.closest('footer, [role="search"], .newsletter-signup, [class*="newsletter" i], [id*="newsletter" i], [class*="cookie" i], [id*="cookie" i]')) return;
      if (el.id && /newsletter|cookie/i.test(el.id)) return;
      const btnOpts = buttonGroupOptions(el);
      const effectiveType = btnOpts ? 'radio' : type;
      const lbl = labelText(el, root);
      const isCombobox = el.getAttribute('role') === 'combobox' || el.hasAttribute('aria-autocomplete') || el.getAttribute('aria-haspopup') === 'listbox';
      const f = {
        tag: tag,
        type: effectiveType,
        name: cap(el.name, 80),
        id: cap(el.id, 80),
        label: lbl,
        section: fieldSection(el, root),
        group_label: btnOpts ? (lbl || radioGroupLabel(el, root)) : ((effectiveType === 'radio' || effectiveType === 'checkbox') ? radioGroupLabel(el, root) : ''),
        combobox: isCombobox,
        button_group: !!btnOpts,
        placeholder: cap(el.getAttribute('placeholder'), 120),
        required: el.required === true || el.getAttribute('aria-required') === 'true',
        disabled: el.disabled === true,
        invalid: (el.validity && !el.validity.valid) || el.getAttribute('aria-invalid') === 'true',
        validation_message: cap(el.validationMessage, 240),
        files: type === 'file' ? Array.from(el.files || []).map((f) => ({name: f.name, size: f.size})) : [],
        value: (type === 'password' || type === 'file') ? '' : cap(el.value, 200),
        accept: cap(el.getAttribute('accept'), 120),
        rect: rectOf(el),
        visible: isVisible(el),
        frame: frameTag,
        options: btnOpts ? btnOpts.map((t) => ({value: t, text: t, selected: false})) : null,
        checked: (type === 'checkbox' || type === 'radio') ? el.checked : null,
      };
      if (tag === 'select') {
        f.options = Array.from(el.options).slice(0, 60).map((o) => ({
          value: cap(o.value, 120),
          text: cap(o.textContent, 120),
          selected: o.selected,
        }));
      }
      fields.push(f);
    });
    root.querySelectorAll('[role="radiogroup"]').forEach((rg) => {
      if (seen.has(rg) || fields.length >= 400) return;
      if (rg.querySelector('input[type="radio"]')) return;
      seen.add(rg);
      const radioOpts = Array.from(rg.querySelectorAll('[role="radio"], button, [role="button"]')).filter((o) => isVisible(o));
      if (!radioOpts.length) return;
      const gLabel = radioGroupLabel(rg, root) || labelText(rg, root);
      const checkedOpt = radioOpts.find((o) => o.getAttribute('aria-checked') === 'true' || o.getAttribute('aria-pressed') === 'true');
      fields.push({
        tag: rg.tagName.toLowerCase(),
        type: 'radio',
        name: cap(rg.getAttribute('name') || rg.id || gLabel, 80),
        id: cap(rg.id, 80),
        label: gLabel,
        section: fieldSection(rg, root),
        group_label: gLabel,
        combobox: false,
        button_group: true,
        aria_widget: true,
        placeholder: '',
        required: rg.getAttribute('aria-required') === 'true',
        disabled: rg.getAttribute('aria-disabled') === 'true',
        invalid: rg.getAttribute('aria-invalid') === 'true',
        validation_message: '',
        files: [],
        value: checkedOpt ? cap(checkedOpt.innerText || checkedOpt.textContent, 120) : '',
        accept: '',
        rect: rectOf(rg),
        visible: isVisible(rg),
        frame: frameTag,
        options: radioOpts.slice(0, 20).map((o) => {
          const t = cap(o.innerText || o.textContent || o.getAttribute('aria-label'), 80);
          return {value: t, text: t, selected: o === checkedOpt};
        }),
        checked: !!checkedOpt,
      });
    });
    root.querySelectorAll('[role="checkbox"]').forEach((cb) => {
      if (seen.has(cb) || fields.length >= 400) return;
      if (cb.querySelector('input[type="checkbox"]') || cb.closest('[role="radiogroup"]')) return;
      if (cb.closest('footer, .newsletter-signup, [class*="cookie" i]')) return;
      if (!isVisible(cb)) return;
      seen.add(cb);
      const lbl = labelText(cb, root) || cap(cb.innerText || cb.textContent, 160);
      fields.push({
        tag: cb.tagName.toLowerCase(),
        type: 'checkbox',
        name: cap(cb.getAttribute('name') || cb.id, 80),
        id: cap(cb.id, 80),
        label: lbl,
        section: fieldSection(cb, root),
        group_label: radioGroupLabel(cb, root),
        combobox: false,
        button_group: false,
        aria_widget: true,
        placeholder: '',
        required: cb.getAttribute('aria-required') === 'true',
        disabled: cb.getAttribute('aria-disabled') === 'true',
        invalid: cb.getAttribute('aria-invalid') === 'true',
        validation_message: '',
        files: [],
        value: cb.getAttribute('aria-checked') === 'true' ? 'true' : '',
        accept: '',
        rect: rectOf(cb),
        visible: true,
        frame: frameTag,
        options: null,
        checked: cb.getAttribute('aria-checked') === 'true',
      });
    });
    root.querySelectorAll('*').forEach((host) => {
      if (host.shadowRoot && fields.length < 400) {
        collectFieldsFromRoot(host.shadowRoot, frameTag ? (frameTag + ':shadow') : 'shadow');
      }
    });
  };
  collectFieldsFromRoot(document, '');
  let crossOriginFrames = 0;
  document.querySelectorAll('iframe').forEach((fr, i) => {
    try {
      if (fr.contentDocument) collectFieldsFromRoot(fr.contentDocument, 'iframe[' + i + ']');
      else crossOriginFrames += 1;
    } catch (e) { crossOriginFrames += 1; }
  });
  const buttons = [];
  const collectButtonsFromRoot = (root, frameTag) => {
    if (!root || buttons.length >= 80) return;
    const seenButtons = new Set();
    const btnSel = 'button, input[type=submit], input[type=button], [role=button], [role=tab]';
    root.querySelectorAll(btnSel).forEach((el) => {
      if (buttons.length >= 80) return;
      const text = cap(el.textContent || el.value || el.getAttribute('aria-label'), 120);
      if (!text) return;
      if (el.closest('.newsletter-signup, [class*="newsletter" i], [id*="newsletter" i]') && !/apply|submit/i.test(text)) return;
      seenButtons.add(el);
      const tag = el.tagName.toLowerCase();
      const btn = {
        text: text, tag: tag,
        type: cap(el.getAttribute('type'), 30), rect: rectOf(el),
        visible: isVisible(el), frame: frameTag,
      };
      if (tag === 'a') btn.href = cap(el.getAttribute('href'), 2048);
      buttons.push(btn);
    });
    const authRe = /log\s*in|sign\s*in|sign\s*up|create\s+account|register|apply/i;
    root.querySelectorAll('a').forEach((el) => {
      if (buttons.length >= 80 || seenButtons.has(el)) return;
      const text = cap(el.textContent || el.getAttribute('aria-label'), 120);
      if (!text || !authRe.test(text)) return;
      buttons.push({
        text: text, tag: 'a',
        type: '', href: cap(el.getAttribute('href'), 2048), rect: rectOf(el),
        visible: isVisible(el), frame: frameTag,
      });
    });
    root.querySelectorAll('*').forEach((host) => {
      if (host.shadowRoot && buttons.length < 80) {
        collectButtonsFromRoot(host.shadowRoot, frameTag ? (frameTag + ':shadow') : 'shadow');
      }
    });
  };
  collectButtonsFromRoot(document, '');
  const bodyText = cap(document.body ? document.body.innerText : '', 4000);
  let hasCaptcha = false;
  try {
    const captchaSel = 'iframe[src*="recaptcha"], iframe[src*="hcaptcha"],'
      + ' .cf-turnstile, iframe[title*="challenge"], iframe[src*="challenge"]';
    hasCaptcha = Array.from(document.querySelectorAll(captchaSel)).some((el) => {
      if (window.top !== window.self && (window.innerWidth <= 0 || window.innerHeight <= 0)) return false;
      const src = String(el.getAttribute('src') || '');
      if (/size=invisible/i.test(src)) return false;
      const st = window.getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return st.display !== 'none' && st.visibility !== 'hidden' && r.width > 0 && r.height > 0;
    });
  } catch (e) {}
  return {
    url: location.href,
    title: cap(document.title, 200),
    fields: fields,
    buttons: buttons,
    has_password: fields.some((f) => f.type === 'password' && f.visible),
    has_file_input: fields.some((f) => f.type === 'file' && f.visible),
    has_captcha: hasCaptcha,
    cross_origin_frames: crossOriginFrames,
    body_text: bodyText,
    inner_width: window.innerWidth,
    inner_height: window.innerHeight,
  };
})()
"""

FILL_JS = r"""
((plan) => {
  const results = [];
  const cssEsc = (v) => (window.CSS && CSS.escape ? CSS.escape(v) : String(v).replace(/"/g, ''));
  const collectRoots = (root, out) => {
    if (!root) return;
    out.push(root);
    root.querySelectorAll('*').forEach((host) => {
      if (host.shadowRoot) collectRoots(host.shadowRoot, out);
    });
  };
  const allRoots = () => {
    const roots = [];
    collectRoots(document, roots);
    document.querySelectorAll('iframe').forEach((fr) => {
      try { if (fr.contentDocument) collectRoots(fr.contentDocument, roots); } catch (e) {}
    });
    return roots;
  };
  const findField = (item) => {
    for (const root of allRoots()) {
      let el = null;
      if (item.id) {
        const esc = cssEsc(item.id);
        el = root.querySelector('input#' + esc + ', select#' + esc
          + ', textarea#' + esc + ', [role="radiogroup"]#' + esc + ', [role="checkbox"]#' + esc);
      }
      if (!el && item.name) {
        const safeName = String(item.name).replace(/["\\]/g, '\\$&');
        el = root.querySelector(
          'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image])[name="' + safeName + '"], '
          + 'select[name="' + safeName + '"], '
          + 'textarea[name="' + safeName + '"]'
        );
      }
      if (!el && item.label) {
        const want = item.label.toLowerCase();
        const candidates = root.querySelectorAll(
          'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]), select, textarea, [role="radiogroup"], [role="checkbox"]'
        );
        for (const cand of candidates) {
          let lab = '';
          if (cand.id) {
            const l = (root.querySelector ? root.querySelector('label[for="' + cssEsc(cand.id) + '"]') : null)
              || document.querySelector('label[for="' + cssEsc(cand.id) + '"]');
            if (l) lab = l.textContent;
          }
          if (!lab) { const p = cand.closest('label'); if (p) lab = p.textContent; }
          if (!lab) lab = cand.getAttribute('aria-label') || '';
          if (!lab) {
            const box = cand.closest('fieldset, .field, .form-group, .application-question, li, [role="group"]');
            if (box && box.querySelectorAll('input, select, textarea').length <= 3) {
              const q = Array.from(box.querySelectorAll('legend, label, .application-label')).find((n) => !n.contains(cand) && n.textContent && n.textContent.trim());
              if (q) lab = q.textContent;
            }
          }
          if (!lab) lab = cand.getAttribute('placeholder') || '';
          const normLab = (lab || '').trim().toLowerCase();
          if (normLab && (normLab.includes(want) || (normLab.length >= 3 && want.includes(normLab)))) { el = cand; break; }
        }
      }
      if (el) return el;
    }
    return null;
  };
  const setNativeValue = (el, value) => {
    const win = (el.ownerDocument && el.ownerDocument.defaultView) || window;
    const proto = el instanceof win.HTMLTextAreaElement ? win.HTMLTextAreaElement.prototype
      : el instanceof win.HTMLSelectElement ? win.HTMLSelectElement.prototype
      : win.HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) desc.set.call(el, value);
    else el.value = value;
    el.dispatchEvent(new win.Event('input', {bubbles: true}));
    el.dispatchEvent(new win.Event('change', {bubbles: true}));
    el.dispatchEvent(new win.Event('blur', {bubbles: true}));
  };
  for (const item of plan) {
    const el = findField(item);
    if (!el) { results.push({key: item.key, ok: false, reason: 'not_found'}); continue; }
    try {
      const elStyle = window.getComputedStyle(el);
      if (elStyle.display === 'none' && el.parentElement) {
        const btns = Array.from(el.parentElement.querySelectorAll('button, [role="button"]'));
        const want = String(item.value).trim().toLowerCase();
        const btn = btns.find((b) => (b.innerText || b.textContent || '').trim().toLowerCase() === want)
          || btns.find((b) => (b.innerText || b.textContent || '').trim().toLowerCase().includes(want));
        if (btn) {
          btn.scrollIntoView({behavior: 'instant', block: 'center'});
          btn.click();
          results.push({key: item.key, ok: true});
          continue;
        }
      }
      if (el.getAttribute('role') === 'radiogroup') {
        const want = String(item.value).trim().toLowerCase();
        const rBtns = Array.from(el.querySelectorAll('[role="radio"], button, [role="button"]'));
        const hit = rBtns.find((b) => (b.innerText || b.textContent || b.getAttribute('aria-label') || '').trim().toLowerCase() === want)
          || rBtns.find((b) => (b.innerText || b.textContent || b.getAttribute('aria-label') || '').trim().toLowerCase().includes(want));
        if (hit) {
          hit.scrollIntoView({behavior: 'instant', block: 'center'});
          hit.click();
          results.push({key: item.key, ok: true});
        } else { results.push({key: item.key, ok: false, reason: 'no_radio_match'}); }
      } else if (el.getAttribute('role') === 'checkbox') {
        const wantOn = String(item.value).toLowerCase() === 'true';
        const isOn = el.getAttribute('aria-checked') === 'true';
        if (isOn !== wantOn) el.click();
        results.push({key: item.key, ok: true});
      } else if (el.tagName === 'SELECT') {
        let matched = null;
        const want = String(item.value).toLowerCase();
        for (const opt of el.options) {
          if (opt.value === item.value || opt.text === item.value) { matched = opt; break; }
        }
        if (!matched) {
          for (const opt of el.options) {
            if (opt.value.toLowerCase().includes(want) || opt.text.toLowerCase().includes(want)) { matched = opt; break; }
          }
        }
        if (matched) { setNativeValue(el, matched.value); results.push({key: item.key, ok: true}); }
        else { results.push({key: item.key, ok: false, reason: 'no_option'}); }
      } else if (el.type === 'radio') {
        const scope = el.closest('form, fieldset, [role="radiogroup"]') || document;
        const group = el.name
          ? scope.querySelectorAll('input[type=radio][name="' + cssEsc(el.name) + '"]')
          : [el];
        const want = String(item.value).toLowerCase();
        let target = null;
        for (const r of group) {
          let lab = '';
          if (r.id) {
            const lr = scope.querySelector('label[for="' + cssEsc(r.id) + '"]');
            if (lr) lab = lr.textContent || '';
          }
          if (!lab && r.closest('label')) lab = r.closest('label').textContent || '';
          lab = (lab || r.value || '').trim();
          if (lab.toLowerCase().includes(want) || String(r.value).toLowerCase() === want) { target = r; break; }
        }
        if (target) {
          if (!target.checked) target.click();
          results.push({key: item.key, ok: true});
        } else { results.push({key: item.key, ok: false, reason: 'no_radio_match'}); }
      } else if (el.type === 'checkbox') {
        const wantOn = String(item.value).toLowerCase() === 'true';
        if (el.checked !== wantOn) el.click();
        results.push({key: item.key, ok: true});
      } else {
        setNativeValue(el, String(item.value));
        results.push({key: item.key, ok: true});
      }
    } catch (err) {
      results.push({key: item.key, ok: false, reason: String(err).slice(0, 120)});
    }
  }
  return results;
})
"""


@dataclass
class FormField:
    """Normalized form control extracted by :data:`EXTRACTOR_JS`."""

    tag: str = "input"
    type: str = "text"
    name: str = ""
    id: str = ""
    label: str = ""
    section: str = ""
    group_label: str = ""
    placeholder: str = ""
    required: bool = False
    value: str = ""
    visible: bool = True
    frame: str = ""
    options: list[dict[str, Any]] | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> FormField:
        return cls(
            tag=str(raw.get("tag") or "input"),
            type=str(raw.get("type") or "text"),
            name=str(raw.get("name") or ""),
            id=str(raw.get("id") or ""),
            label=str(raw.get("label") or ""),
            section=str(raw.get("section") or ""),
            group_label=str(raw.get("group_label") or ""),
            placeholder=str(raw.get("placeholder") or ""),
            required=bool(raw.get("required", False)),
            value=str(raw.get("value") or ""),
            visible=bool(raw.get("visible", True)),
            frame=str(raw.get("frame") or ""),
            options=list(raw["options"]) if isinstance(raw.get("options"), list) else None,
        )


@dataclass
class PageSnapshot:
    """Structured perception of one page (extractor output, strictly bounded)."""

    url: str = ""
    title: str = ""
    fields: list[dict[str, Any]] = field(default_factory=list)
    buttons: list[dict[str, Any]] = field(default_factory=list)
    has_password: bool = False
    has_file_input: bool = False
    has_captcha: bool = False
    cross_origin_frames: int = 0
    body_text: str = ""

    @property
    def visible_fields(self) -> list[dict[str, Any]]:
        return [f for f in self.fields if f.get("visible")]

    def field_label(self, f: dict[str, Any]) -> str:
        for key in ("label", "placeholder", "group_label", "name", "id"):
            val = str(f.get(key) or "").strip()
            if val:
                return val
        return ""

    def find_button(self, *needles: str) -> dict[str, Any] | None:
        lowered = [n.lower() for n in needles if n]
        for button in self.buttons:
            if not button.get("visible"):
                continue
            text = str(button.get("text", "")).lower()
            if any(n in text for n in lowered):
                return button
        return None


@dataclass
class PageClassification:
    page_type: str
    reason: str
    confidence: float
    captcha: bool = False


_DEAD_KEYWORDS = (
    "no longer accepting applications",
    "this job has expired",
    "job posting has expired",
    "position has been filled",
    "posting is no longer available",
    "no longer accepting",
    "page not found",
)
_APPLY_KEYWORDS = ("apply", "apply now", "apply with", "start application")
_NEXT_KEYWORDS = ("continue", "next", "next step", "review application")
_REVIEW_KEYWORDS = (
    "review your application",
    "review your answers",
    "verify your information",
    "before you submit",
)

_AUTH_OR_EXTERNAL_PHRASES = (
    "sign in",
    "log in",
    "login",
    "sign up",
    "create account",
    "register",
    "with google",
    "with linkedin",
    "company website",
    "apply externally",
)
_PURE_STEP_ADVANCE_LABELS = frozenset(
    {
        "continue",
        "next",
        "next step",
        "save and continue",
        "save & continue",
        "save and next",
        "save & next",
        "review",
        "review application",
    }
)
_FINAL_SUBMIT_WORD_RE = re.compile(r"\b(submit|send|confirm|finish|complete|done|lodge)\b")
_FORM_APPLY_WORD_RE = re.compile(r"\bapply\b")
_LANDING_ENTRY_PHRASES = (
    "easy apply",
    "quick apply",
    "apply now",
    "apply on company website",
    "apply externally",
    "apply for ",
    "apply to ",
    "apply here",
    "apply today",
    "apply online",
    "start application",
    "begin application",
)
_NON_SUBMIT_SECONDARY_RE = re.compile(
    r"\b(?:submit and continue|submit & continue|submit and next|submit & next|"
    r"cancel|back|previous|close|discard|edit|save draft|upload|attach|browse|"
    r"remove|delete|search|filter|clear|reset)\b"
)
_STEP_SUBMIT_PHRASES = (
    "submit and continue",
    "submit & continue",
    "submit and next",
    "submit & next",
)

_EEO_QUESTION_RE = re.compile(
    r"\b(?:"
    r"gender(?:\s+identity)?|pronouns?|sex(?:ual\s+orientation)?|lgbtq|"
    r"race|ethnicity|ethnic|hispanic|latino|latina|latinx|"
    r"veteran(?:\s+status)?|protected\s+veteran|"
    r"disability(?:\s+status)?|disabled|"
    r"self[- ]?identify|equal\s+(?:employment\s+)?opportunity|eeo|"
    r"i\s+decline\s+to\s+answer"
    r")\b",
    re.IGNORECASE,
)
_DECLINE_ANSWER_RE = re.compile(
    r"^\s*(?:"
    r"decline(?:\s+to\s+(?:self[- ]?identify|state|answer))?|"
    r"i\s+decline\s+to\s+answer(?:\s+the\s+following\s+questions\.?)?|"
    r"prefer\s+not\s+to\s+(?:say|answer|disclose)|"
    r"(?:i\s+)?do\s+not\s+wish\s+to\s+(?:answer|disclose|self[- ]?identify)|"
    r"(?:i\s+)?don'?t\s+wish\s+to\s+(?:answer|disclose|self[- ]?identify)|"
    r"rather\s+not\s+(?:say|answer)|"
    r"choose\s+not\s+to\s+(?:answer|self[- ]?identify)"
    r")\s*\.?\s*$",
    re.IGNORECASE,
)

FIELD_ALIASES: dict[str, list[str]] = {
    "email": ["email", "e-mail", "email address", "email id"],
    "phone": ["phone", "phone number", "telephone", "mobile", "cell", "contact number"],
    "name": ["name", "full name", "your name"],
    "first_name": ["first name", "given name"],
    "last_name": ["last name", "family name", "surname"],
    "linkedin": ["linkedin", "linkedin url", "linkedin profile"],
    "github": ["github", "github url", "github profile"],
    "portfolio": ["portfolio", "portfolio url", "personal website", "website"],
    "location": ["location", "city", "address", "current location"],
    "country": ["country", "country of residence", "residence", "nationality"],
    "skills": ["skills", "skill set", "technologies", "tech stack", "programming languages"],
    "notice": ["notice period", "notice", "availability"],
    "work_authorization": ["work authorization", "authorized to work", "visa", "sponsorship"],
    "cover_letter": ["cover letter", "letter", "letter of interest"],
    "summary": [
        "tell us about yourself",
        "about yourself",
        "about you",
        "introduce yourself",
        "professional summary",
        "bio",
    ],
    "current_employer": ["current employer", "employer", "current company", "company name"],
}


def is_eeo_question(label: str) -> bool:
    return bool(_EEO_QUESTION_RE.search(str(label or "")))


def is_decline_answer(value: str) -> bool:
    return bool(_DECLINE_ANSWER_RE.match(str(value or "").strip()))


def classify_consent_checkbox(field_label: str, field_type: str) -> str | None:
    """Return 'true' for genuine accuracy/privacy confirmations; None for marketing opt-ins."""
    if (field_type or "").lower() != "checkbox":
        return None
    low = (field_label or "").lower().strip()
    if any(
        m in low
        for m in (
            "marketing",
            "newsletter",
            "promotional",
            "whatsapp",
            "updates from",
            "receive emails",
            "offers",
        )
    ):
        return None
    if any(
        kw in low
        for kw in (
            "confirm",
            "acknowledge",
            "information above is accurate",
            "consent",
            "certify",
            "attest",
            "i agree",
            "terms and conditions",
            "privacy policy",
        )
    ):
        return "true"
    return None


def match_profile_field(field_label: str, profile_map: dict[str, str]) -> tuple[str, str, float] | None:
    """Match a DOM field label to a canonical profile fact without guessing EEO/demographic questions."""
    if is_eeo_question(field_label):
        return None
    cleaned = re.sub(r"[_-]+", " ", (field_label or "").lower())
    low = re.sub(r"\s+", " ", cleaned).strip().rstrip("*:")
    if not low:
        return None
    for key, aliases in FIELD_ALIASES.items():
        if key in profile_map and profile_map[key] and (low == key or low in aliases):
            return profile_map[key], "profile", 1.0
    best_key: str | None = None
    best_ratio = 0.0
    for key, aliases in FIELD_ALIASES.items():
        if not profile_map.get(key):
            continue
        for alias in aliases:
            ratio = difflib.SequenceMatcher(None, low, alias).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_key = key
    if best_key and best_ratio >= 0.78:
        return profile_map[best_key], "profile-fuzzy", round(best_ratio, 3)
    return None


def extract_snapshot(target: Any) -> PageSnapshot:
    """Run :data:`EXTRACTOR_JS` against a BrowserSession or Playwright Page, returning bounded PageSnapshot."""
    raw: Any = None
    if hasattr(target, "_run_on_browser_thread") and getattr(target, "_page", None) is not None:
        raw = target._run_on_browser_thread(lambda page: page.evaluate(EXTRACTOR_JS))
    elif hasattr(target, "_page") and getattr(target, "_page", None) is not None:
        raw = target._page.evaluate(EXTRACTOR_JS)
    elif hasattr(target, "evaluate"):
        raw = target.evaluate(EXTRACTOR_JS)
    if not isinstance(raw, dict):
        return PageSnapshot()

    fields = [dict(f) for f in (raw.get("fields") or []) if isinstance(f, dict)][:MAX_SNAPSHOT_FIELDS]
    buttons = [dict(b) for b in (raw.get("buttons") or []) if isinstance(b, dict)][:MAX_SNAPSHOT_BUTTONS]
    return PageSnapshot(
        url=str(raw.get("url") or ""),
        title=str(raw.get("title") or "")[:200],
        fields=fields,
        buttons=buttons,
        has_password=bool(raw.get("has_password")),
        has_file_input=bool(raw.get("has_file_input")),
        has_captcha=bool(raw.get("has_captcha")),
        cross_origin_frames=int(raw.get("cross_origin_frames") or 0),
        body_text=str(raw.get("body_text") or "")[:MAX_BODY_TEXT_CHARS],
    )


def apply_fill_plan(target: Any, plan: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Execute :data:`FILL_JS` on a BrowserSession or Page. Field values are never logged."""
    if not plan:
        return []
    safe_plan = [
        {
            "key": str(item.get("key") or item.get("label") or ""),
            "id": str(item.get("id") or ""),
            "name": str(item.get("name") or ""),
            "label": str(item.get("label") or ""),
            "value": str(item.get("value") or ""),
        }
        for item in plan
    ]
    log.debug("form_decoder.apply_fill_plan count=%d values=[REDACTED]", len(safe_plan))
    res: Any = None
    if hasattr(target, "_run_on_browser_thread") and getattr(target, "_page", None) is not None:
        res = target._run_on_browser_thread(lambda page: page.evaluate(FILL_JS, safe_plan))
    elif hasattr(target, "_page") and getattr(target, "_page", None) is not None:
        res = target._page.evaluate(FILL_JS, safe_plan)
    elif hasattr(target, "evaluate"):
        res = target.evaluate(FILL_JS, safe_plan)
    return list(res) if isinstance(res, list) else []


_MISSING = object()


def _has_live_browser_thread(target: Any) -> bool:
    if not hasattr(target, "_run_on_browser_thread"):
        return False
    thr = getattr(target, "_browser_thread", _MISSING)
    if thr is _MISSING:
        return True  # Lightweight mock exposing _run_on_browser_thread directly
    return thr is not None and bool(getattr(thr, "is_alive", lambda: False)())


def has_visible_captcha(target: Any) -> bool | None:
    """Return True/False from live DOM visible non-invisible CAPTCHA check, or None if unavailable."""
    if _has_live_browser_thread(target) and getattr(target, "_page", None) is not None:
        res = target._run_on_browser_thread(
            lambda p: p.evaluate(CAPTCHA_VISIBLE_JS) if hasattr(p, "evaluate") else None
        )
        return res if isinstance(res, bool) else None
    page = getattr(target, "_page", None) if not hasattr(target, "evaluate") else target
    if page is not None and hasattr(page, "evaluate"):
        res = page.evaluate(CAPTCHA_VISIBLE_JS)
        return res if isinstance(res, bool) else None
    return None


def _parse_frame_index(frame: str | int | None) -> int | None:
    if isinstance(frame, int) and frame >= 0:
        return frame
    if isinstance(frame, str) and frame.strip():
        match = re.search(r"iframe\[(\d+)\]", frame)
        if match:
            return int(match.group(1))
    return None


def build_file_input_selector(field: dict[str, Any] | None) -> tuple[str | None, int | None]:
    """Return an explicit ``(selector, frame_index)`` for a specific file input field."""
    if not isinstance(field, dict):
        return None, None
    frame_index = _parse_frame_index(field.get("frame"))
    fid = str(field.get("id") or "").strip()
    fname = str(field.get("name") or "").strip()
    if fid:
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", fid):
            return f"#{fid}", frame_index
        esc_id = fid.replace("\\", "\\\\").replace('"', '\\"')
        return f'input[type="file"][id="{esc_id}"]', frame_index
    if fname:
        esc_name = fname.replace("\\", "\\\\").replace('"', '\\"')
        return f'input[type="file"][name="{esc_name}"]', frame_index
    return None, frame_index


def attach_resume_file(
    target: Any,
    file_path: str,
    *,
    selector: str | None = None,
    frame_index: int | None = None,
) -> dict[str, Any]:
    """Attach an ArtifactStorage-resolved local file path to a resume file input (never logging contents)."""
    if not file_path or not os.path.isfile(file_path):
        return {"ok": False, "error": "file_not_found"}
    size_bytes = os.path.getsize(file_path)
    sel = selector or 'input[type="file"]'
    explicit_sel = bool(selector)

    if frame_index is None and hasattr(target, "upload_resume"):
        try:
            target.upload_resume(file_path, selector=selector)
            return {"ok": True, "selector": sel, "sizeBytes": size_bytes, "logged": True}
        except ValueError:
            pass  # Top frame may have no file input when the form lives in a child iframe
        except Exception as exc:  # noqa: BLE001 — log and fall through to multi-frame locator scan
            log.warning("form_decoder.upload_resume_error err=%s", type(exc).__name__)

    if hasattr(target, "_run_on_browser_thread") and getattr(target, "_page", None) is not None:
        def _attach_any_frame(page: Any) -> str | None:
            if frame_index is not None:
                # Try Playwright frame_locator first for explicit iframe index targeting.
                if hasattr(page, "frame_locator"):
                    try:
                        fl = page.frame_locator("iframe").nth(frame_index).locator(sel)
                        if fl.count() > 0:
                            fl.first.set_input_files(file_path)
                            return f"iframe[{frame_index}] {sel}"
                    except Exception as exc:  # noqa: BLE001
                        log.debug("form_decoder.frame_locator_skipped idx=%d error=%s", frame_index, type(exc).__name__)
                frames = list(getattr(page, "frames", ()) or ())
                for cand_idx in (frame_index + 1, frame_index):
                    if 0 <= cand_idx < len(frames):
                        try:
                            floc = frames[cand_idx].locator(sel)
                            if floc.count() > 0:
                                floc.first.set_input_files(file_path)
                                return f"iframe[{frame_index}] {sel}"
                        except Exception as exc:  # noqa: BLE001
                            log.debug("form_decoder.attach_frame_skipped idx=%d error=%s", cand_idx, type(exc).__name__)
                return None

            loc = page.locator(sel)
            if loc.count() > 0:
                loc.first.set_input_files(file_path)
                return sel
            for idx, frame in enumerate(getattr(page, "frames", ()) or ()):
                try:
                    floc = frame.locator(sel)
                    if floc.count() > 0:
                        floc.first.set_input_files(file_path)
                        return f"iframe[{idx}] {sel}"
                except Exception as exc:  # noqa: BLE001 — inaccessible/cross-origin frame
                    log.debug("form_decoder.attach_frame_skipped idx=%d error=%s", idx, type(exc).__name__)
                    continue
            return None

        try:
            matched_sel = target._run_on_browser_thread(_attach_any_frame)
            if matched_sel:
                if hasattr(target, "_log"):
                    target._log(
                        "upload-resume",
                        getattr(target, "current_url", ""),
                        detail=f"selector={matched_sel} file=[REDACTED] size={size_bytes} bytes",
                    )
                return {"ok": True, "selector": matched_sel, "sizeBytes": size_bytes, "logged": True}
        except Exception as exc:  # noqa: BLE001
            log.warning("form_decoder.attach_any_frame_error err=%s", type(exc).__name__)
            return {"ok": False, "error": type(exc).__name__, "selector": sel, "sizeBytes": size_bytes}

    locator_target = getattr(target, "_page", None) if not hasattr(target, "locator") else target
    if locator_target is not None and hasattr(locator_target, "locator"):
        selectors = [selector] if explicit_sel else [sel, 'input[name*="resume" i]', 'input[id*="resume" i]']
        last_err: str | None = None
        for cand_sel in selectors:
            if not cand_sel:
                continue
            try:
                loc = locator_target.locator(cand_sel)
                if loc.count() > 0:
                    loc.first.set_input_files(file_path)
                    return {"ok": True, "selector": cand_sel, "sizeBytes": size_bytes}
            except Exception as exc:  # noqa: BLE001
                last_err = type(exc).__name__
                log.debug("form_decoder.locator_selector_failed sel=%s err=%s", cand_sel, last_err)
                continue
        if last_err:
            return {"ok": False, "error": last_err, "selector": sel, "sizeBytes": size_bytes}
    return {"ok": False, "error": "no_file_input", "selector": sel, "sizeBytes": size_bytes}


def _clean_option_texts(options: list[Any] | None) -> list[str]:
    placeholders = {"", "select", "select...", "choose", "choose...", "please select", "-- select --"}
    seen: set[str] = set()
    out: list[str] = []
    for opt in options or []:
        txt = (
            str(opt.get("text") or opt.get("value") or "").strip()
            if isinstance(opt, dict)
            else str(opt or "").strip()
        )
        low = txt.lower()
        if not txt or low in placeholders or low in seen:
            continue
        seen.add(low)
        out.append(txt)
    return out[:40]


def normalize_yesno_for_options(
    value: str, options: list[dict[str, Any]] | list[str] | None
) -> str:
    """Normalize boolean/sponsorship phrasing to canonical 'Yes'/'No' when options are binary."""
    raw = str(value or "").strip()
    if not options:
        return raw
    texts = {
        (
            str(o.get("text", "") or o.get("value", ""))
            if isinstance(o, dict)
            else str(o)
        ).strip().lower()
        for o in options
    }
    if not {"yes", "no"}.issubset(texts):
        return raw
    low = raw.lower()
    if low in (
        "yes", "y", "true", "1", "authorized", "required", "will require",
        "requires_now", "may_require_future", "authorized_sponsorship_required",
    ):
        return "Yes"
    if low in (
        "no", "n", "false", "0", "not required", "not_required", "does_not_require",
        "none", "no sponsorship", "authorized_no_sponsorship",
    ) or any(
        p in low for p in ("not require", "do not need", "no sponsorship", "not authorized")
    ):
        return "No"
    if low.startswith(("yes,", "yes ")):
        return "Yes"
    if low.startswith(("no,", "no ")):
        return "No"
    return raw


def _eval_for_frame(target: Any, js: str, frame: str = "") -> Any:
    frame_idx = _parse_frame_index(frame)

    def _run_on_page(page: Any) -> Any:
        if frame_idx is not None:
            frames = list(getattr(page, "frames", ()) or ())
            for cand_idx in (frame_idx + 1, frame_idx):
                if 0 <= cand_idx < len(frames) and hasattr(frames[cand_idx], "evaluate"):
                    return frames[cand_idx].evaluate(js)
        return page.evaluate(js)

    if hasattr(target, "_run_on_browser_thread") and getattr(target, "_page", None) is not None:
        return target._run_on_browser_thread(_run_on_page)
    page = getattr(target, "_page", None) if not hasattr(target, "evaluate") else target
    if page is not None and hasattr(page, "evaluate"):
        return _run_on_page(page)
    return None


def probe_combobox_options(
    target: Any, f: dict[str, Any], *, wait_seconds: float = 0.25
) -> list[str]:
    """Briefly open an unresolved role=combobox to capture live option labels (ported from V2)."""
    existing = _clean_option_texts(f.get("options"))
    if existing or not f.get("combobox"):
        return existing
    frame = str(f.get("frame", "") or "")
    cfg_json = json.dumps(
        {
            "id": f.get("id", ""),
            "name": f.get("name", ""),
            "label": f.get("label") or "",
            "placeholder": f.get("placeholder", ""),
        }
    )
    open_js = f"""((cfg) => {{
        const cssEsc = (v) => (window.CSS && CSS.escape ? CSS.escape(v) : String(v).replace(/"/g, ''));
        let el = cfg.id ? document.getElementById(cfg.id) : null;
        if (!el && cfg.name) el = document.querySelector('input[name="' + cssEsc(cfg.name) + '"]');
        if (!el && cfg.placeholder) el = Array.from(document.querySelectorAll('input')).find((i) => (i.placeholder || '') === cfg.placeholder);
        if (!el && cfg.label) {{
            const want = cfg.label.toLowerCase();
            for (const inp of document.querySelectorAll('input[role="combobox"], input')) {{
                let cur = inp.parentElement;
                let hit = (inp.getAttribute('aria-label') || '').toLowerCase().includes(want);
                for (let i = 0; i < 4 && cur && !hit; i += 1, cur = cur.parentElement) {{
                    const q = cur.querySelector(':scope > label, :scope > legend');
                    if (q && (q.textContent || '').toLowerCase().includes(want)) hit = true;
                }}
                if (hit) {{ el = inp; break; }}
            }}
        }}
        if (!el) return false;
        el.scrollIntoView({{block: 'center'}});
        const target = el.closest('.select-shell')?.querySelector('button[aria-label*="Toggle" i]') || el.closest('.select__control') || el;
        if (el.getAttribute('aria-expanded') !== 'true') {{
            for (const ev of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {{
                target.dispatchEvent(new MouseEvent(ev, {{bubbles: true, cancelable: true, view: window}}));
            }}
        }}
        el.focus();
        el.dispatchEvent(new KeyboardEvent('keydown', {{key: 'ArrowDown', keyCode: 40, bubbles: true}}));
        return true;
    }})({cfg_json})"""
    try:
        opened = _eval_for_frame(target, open_js, frame)
    except Exception:  # noqa: BLE001
        return []
    if opened is not True:
        return []
    if wait_seconds > 0:
        time.sleep(wait_seconds)
    read_js = f"""((cfg) => {{
        const cssEsc = (v) => (window.CSS && CSS.escape ? CSS.escape(v) : String(v).replace(/"/g, ''));
        let el = cfg.id ? document.getElementById(cfg.id) : document.activeElement;
        if (!el && cfg.name) el = document.querySelector('input[name="' + cssEsc(cfg.name) + '"]');
        const ctrlId = el && el.getAttribute ? el.getAttribute('aria-controls') : null;
        const scope = (ctrlId ? document.getElementById(ctrlId) : null) || (el && el.closest ? el.closest('.select-shell, .select__container') : null) || document;
        const items = Array.from(scope.querySelectorAll('[role="option"], [role="listbox"] li, .select__option')).filter((o) => {{
            const r = o.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        }});
        return items.slice(0, 40).map((o) => (o.innerText || o.textContent || '').trim()).filter(Boolean);
    }})({cfg_json})"""
    scraped: list[str] = []
    try:
        res = _eval_for_frame(target, read_js, frame)
        if isinstance(res, list):
            scraped = _clean_option_texts(res)
    except Exception:  # noqa: BLE001
        scraped = []
    close_js = f"""((cfg) => {{
        const el = (cfg.id ? document.getElementById(cfg.id) : null) || document.activeElement;
        if (el) {{
            el.dispatchEvent(new KeyboardEvent('keydown', {{key: 'Escape', keyCode: 27, bubbles: true}}));
            if (el.getAttribute && el.getAttribute('aria-expanded') === 'true') {{
                const toggle = el.closest('.select-shell')?.querySelector('button[aria-label*="Toggle" i]');
                if (toggle) toggle.click();
            }}
            if (typeof el.blur === 'function') el.blur();
        }}
        return true;
    }})({cfg_json})"""
    try:
        _eval_for_frame(target, close_js, frame)
    except Exception as exc:  # noqa: BLE001
        log.debug("form_decoder.probe_combobox_close_failed error=%s", type(exc).__name__)
    return scraped


def fill_combobox(
    target: Any,
    f: dict[str, Any],
    label: str,
    value: str,
    *,
    options_hint: list[str] | None = None,
    wait_seconds: float = 0.7,
) -> dict[str, Any]:
    """Type into a role=combobox input and pick a matching autocomplete option (ported from V2)."""
    frame = str(f.get("frame", "") or "")
    norm_value = normalize_yesno_for_options(value, options_hint or f.get("options"))
    queries = [norm_value.strip()]
    first_part = norm_value.split(",")[0].strip()
    if first_part and first_part not in queries:
        queries.append(first_part)
    cfg_base = {
        "id": f.get("id", ""),
        "name": f.get("name", ""),
        "label": f.get("label") or label,
        "placeholder": f.get("placeholder", ""),
    }
    chosen: str | None = None
    saw_options = False
    for query in queries:
        if not query:
            continue
        cfg_json = json.dumps({**cfg_base, "query": query})
        type_js = f"""((cfg) => {{
            const cssEsc = (v) => (window.CSS && CSS.escape ? CSS.escape(v) : String(v).replace(/"/g, ''));
            let el = cfg.id ? document.getElementById(cfg.id) : null;
            if (!el && cfg.name) el = document.querySelector('input[name="' + cssEsc(cfg.name) + '"]');
            if (!el && cfg.label) {{
                const want = cfg.label.toLowerCase();
                for (const inp of document.querySelectorAll('input')) {{
                    let cur = inp.parentElement;
                    let hit = (inp.getAttribute('aria-label') || '').toLowerCase().includes(want);
                    for (let i = 0; i < 4 && cur && !hit; i += 1, cur = cur.parentElement) {{
                        if (cur.querySelectorAll('input, select, textarea').length <= 2) {{
                            const q = cur.querySelector(':scope > label, :scope > legend');
                            if (q && (q.textContent || '').toLowerCase().includes(want)) hit = true;
                        }}
                    }}
                    if (hit) {{ el = inp; break; }}
                }}
            }}
            if (!el && cfg.placeholder) el = Array.from(document.querySelectorAll('input')).find((i) => (i.placeholder || '') === cfg.placeholder);
            if (!el) return false;
            el.scrollIntoView({{block: 'center'}});
            const target = el.closest('.select-shell')?.querySelector('button[aria-label*="Toggle" i]') || el.closest('.select__control') || el;
            if (el.getAttribute('aria-expanded') !== 'true') {{
                for (const ev of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {{
                    target.dispatchEvent(new MouseEvent(ev, {{bubbles: true, cancelable: true, view: window}}));
                }}
            }}
            el.focus();
            const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
            if (desc && desc.set) desc.set.call(el, cfg.query);
            else el.value = cfg.query;
            el.dispatchEvent(new Event('input', {{bubbles: true}}));
            el.dispatchEvent(new Event('change', {{bubbles: true}}));
            return true;
        }})({cfg_json})"""
        try:
            ok = _eval_for_frame(target, type_js, frame)
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            break
        if wait_seconds > 0:
            time.sleep(wait_seconds)
        pick_cfg = json.dumps({**cfg_base, "query": query.lower()})
        pick_js = f"""((cfg) => {{
            const cssEsc = (v) => (window.CSS && CSS.escape ? CSS.escape(v) : String(v).replace(/"/g, ''));
            let el = cfg.id ? document.getElementById(cfg.id) : null;
            if (!el && cfg.name) el = document.querySelector('input[name="' + cssEsc(cfg.name) + '"]');
            if (!el) el = document.activeElement;
            const ctrlId = el && el.getAttribute ? el.getAttribute('aria-controls') : null;
            const scope = (ctrlId ? document.getElementById(ctrlId) : null) || (el && el.closest ? el.closest('.select-shell, .select__container') : null) || document;
            const opts = Array.from(scope.querySelectorAll('[role="option"], [role="listbox"] li, .select__option')).filter((o) => {{
                const r = o.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
            }});
            const inSelectShell = !!(el && el.closest && el.closest('.select-shell'));
            if (!opts.length) return {{ok: false, has_opts: inSelectShell}};
            const q = cfg.query;
            const strictBinary = (q === 'yes' || q === 'no' || q === 'true' || q === 'false');
            const score = (o) => {{
                const t = (o.innerText || o.textContent || '').trim().toLowerCase();
                if (t === q || t.startsWith(q + ' ') || t.startsWith(q + ',') || t.startsWith(q + '+')) return 0;
                if (t.split(/[^a-z0-9]+/).includes(q)) return 1;
                if (!strictBinary && (t.startsWith(q) || (q.length >= 4 && t.includes(q)))) return 2;
                return 3;
            }};
            const scored = opts.map((o) => ({{o, s: score(o)}})).sort((a, b) => a.s - b.s);
            if (!scored.length || scored[0].s >= 3) return {{ok: false, has_opts: true}};
            const pickedEl = scored[0].o;
            for (const ev of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {{
                pickedEl.dispatchEvent(new MouseEvent(ev, {{bubbles: true, cancelable: true, view: window}}));
            }}
            return {{ok: true, picked: (pickedEl.innerText || pickedEl.textContent || '').trim().slice(0, 120)}};
        }})({pick_cfg})"""
        try:
            picked = _eval_for_frame(target, pick_js, frame)
        except Exception:  # noqa: BLE001
            picked = None
        if isinstance(picked, dict):
            if picked.get("ok") and picked.get("picked"):
                chosen = str(picked["picked"])
                break
            if picked.get("has_opts"):
                saw_options = True
        elif isinstance(picked, str) and picked.strip():
            chosen = picked.strip()
            break

    if chosen:
        return {"ok": True, "picked": chosen, "source": "combobox", "saw_options": True}
    if not saw_options and norm_value.strip().lower() not in ("yes", "no", "true", "false"):
        fallback_plan = [
            {
                "key": (label or "")[:80],
                "id": f.get("id", ""),
                "name": f.get("name", ""),
                "label": f.get("label") or label,
                "frame": frame,
                "value": norm_value,
            }
        ]
        try:
            res = apply_fill_plan(target, fallback_plan)
            if res and res[0].get("ok"):
                return {
                    "ok": True,
                    "picked": norm_value,
                    "source": "combobox_text",
                    "saw_options": False,
                }
        except Exception as exc:  # noqa: BLE001
            log.debug("form_decoder.fill_combobox_fallback_failed error=%s", type(exc).__name__)
    return {
        "ok": False,
        "picked": None,
        "source": "unresolved",
        "saw_options": saw_options,
        "options_hint": list(options_hint or []),
    }


_normalize_yesno_for_options = normalize_yesno_for_options
_probe_combobox_options = probe_combobox_options
_fill_combobox = fill_combobox


def capture_vision_fallback(target: Any, *, reason: str = "opaque_dom") -> dict[str, Any]:
    """Capture a viewport screenshot descriptor when DOM extraction is opaque or empty."""
    if hasattr(target, "capture_viewport_frame"):
        frame = target.capture_viewport_frame()
        if isinstance(frame, dict) and frame.get("data"):
            return {
                "ok": True,
                "reason": reason,
                "mimeType": frame.get("mimeType", "image/jpeg"),
                "dataBase64": frame["data"],
                "width": frame.get("width", 1280),
                "height": frame.get("height", 800),
            }
    if hasattr(target, "screenshot") and callable(target.screenshot):
        try:
            shot = target.screenshot()
            if isinstance(shot, (bytes, bytearray)) and shot:
                return {
                    "ok": True,
                    "reason": reason,
                    "mimeType": "image/png",
                    "dataBase64": base64.b64encode(bytes(shot)).decode("ascii"),
                    "width": 1280,
                    "height": 800,
                }
        except Exception as exc:  # noqa: BLE001
            log.debug("form_decoder.vision_fallback_failed error=%s", type(exc).__name__)
    return {"ok": False, "reason": reason, "mimeType": None, "dataBase64": None}


def is_landing_entry_button(button: dict[str, Any]) -> bool:
    text = str(button.get("text", "")).strip().lower()
    if not text or _FINAL_SUBMIT_WORD_RE.search(text):
        return False
    return text in ("apply", "application") or any(p in text for p in _LANDING_ENTRY_PHRASES)


def is_step_advance_button(button: dict[str, Any]) -> bool:
    text = str(button.get("text", "")).strip().lower()
    if not text or _FINAL_SUBMIT_WORD_RE.search(text) or _FORM_APPLY_WORD_RE.search(text):
        return False
    if any(p in text for p in _AUTH_OR_EXTERNAL_PHRASES):
        return False
    return text in _PURE_STEP_ADVANCE_LABELS or text.startswith(("next ", "continue to "))


def is_final_submit_button(button: dict[str, Any], page_type: str | None = None) -> bool:
    if page_type == "FINAL_REVIEW":
        return True
    text = str(button.get("text", "")).strip().lower()
    if any(p in text for p in _AUTH_OR_EXTERNAL_PHRASES):
        return False
    tag = str(button.get("tag", "")).strip().lower()
    btype = str(button.get("type", "")).strip().lower()
    landing_entry = is_landing_entry_button(button)
    if page_type in {"LANDING_PAGE", "PORTAL_LANDING"} and landing_entry:
        return False
    if any(re.search(rf"\b{re.escape(p)}\b", text) for p in _STEP_SUBMIT_PHRASES):
        return False
    has_submit_word = bool(_FINAL_SUBMIT_WORD_RE.search(text) or _FORM_APPLY_WORD_RE.search(text))
    if _NON_SUBMIT_SECONDARY_RE.search(text) and not (
        tag in {"input", "button"} and btype == "submit" and has_submit_word
    ):
        return False
    if not landing_entry and tag in {"input", "button"} and (btype == "submit" or not btype):
        return True
    if _FINAL_SUBMIT_WORD_RE.search(text):
        return True
    if page_type in {"FORM_STEP", "UNKNOWN"}:
        if _FORM_APPLY_WORD_RE.search(text):
            return True
        if tag in {"input", "button"} and btype == "submit":
            return True
    return False


def find_next_button(snapshot: PageSnapshot) -> dict[str, Any] | None:
    for b in snapshot.buttons:
        if b.get("visible") and is_step_advance_button(b):
            return b
    return None


def find_submit_button(snapshot: PageSnapshot) -> dict[str, Any] | None:
    for b in snapshot.buttons:
        if (
            b.get("visible")
            and not is_step_advance_button(b)
            and is_final_submit_button(b, "FORM_STEP")
        ):
            return b
    return None


def classify_page(snapshot: PageSnapshot) -> PageClassification:
    body = (snapshot.body_text or "").lower()
    url = (snapshot.url or "").lower()
    visible = snapshot.visible_fields
    n_visible = len(visible)

    if any(k in body for k in _DEAD_KEYWORDS):
        return PageClassification("DEAD_EXPIRED", "body contains expiry keywords", 0.95)
    captcha = snapshot.has_captcha
    emailish = any(
        f.get("type") == "email" or "email" in snapshot.field_label(f).lower() for f in visible
    )
    login_url = any(s in url for s in ("/login", "/signin", "/sign-in", "/auth", "session/new"))
    login_text = any(s in body for s in ("sign in to continue", "log in to continue", "please sign in"))
    if snapshot.has_password and (emailish or login_url or login_text) and not snapshot.has_file_input and n_visible <= 4:
        return PageClassification("AUTHENTICATION_WALL", "password + login markers", 0.9, captcha=captcha)
    if any(k in body for k in _REVIEW_KEYWORDS) and n_visible <= 2:
        return PageClassification("FINAL_REVIEW", "review phrasing with <=2 inputs", 0.85, captcha=captcha)
    if snapshot.has_file_input or n_visible >= 3:
        return PageClassification("FORM_STEP", f"{n_visible} visible fields", 0.9, captcha=captcha)
    if snapshot.find_button(*_APPLY_KEYWORDS):
        return PageClassification("PORTAL_LANDING", "apply trigger button found", 0.8, captcha=captcha)
    if snapshot.find_button(*_NEXT_KEYWORDS) and n_visible >= 1:
        return PageClassification("FORM_STEP", "next/continue button with inputs", 0.7, captcha=captcha)
    return PageClassification("UNKNOWN", "no heuristic matched", 0.2, captcha=captcha)
