/* DriveMirror homepage behaviour. Plain ES2017 in one IIFE, no build step; works from file:// and any
   static host. Data globals: DM_PAPER (paper.js), DM_LEADERBOARD (leaderboard.js), DM_SCENES (scenes.js),
   DM_RUBRICS (rubrics.js), DM_BEV (bev.js).
   Motion: hero rise-in (800 ms, 80 ms stagger), reveal on scroll (800 ms, ease-out, 80 ms stagger), bars that
   grow on entry and after every re-render (850 ms, 35 ms stagger capped at 6 rows). Everything is off under
   reduced motion. */
(function () {
  "use strict";

  var P = window.DM_PAPER || {};
  var LB = window.DM_LEADERBOARD || null;
  /* Main table: the paper's printed Tab. main. */
  var MAIN = P.main || (LB && LB.v2c && LB.it2c ? { v2c: LB.v2c, it2c: LB.it2c } : null);
  var S = window.DM_SCENES || { scenes: [], agents: [], aerial: [] };
  var R = window.DM_RUBRICS || {};
  var B = window.DM_BEV || {};
  var AG = {};
  (P.agents || []).forEach(function (a) { AG[a.slug] = a; });

  var EASE = "cubic-bezier(.22,1,.36,1)";
  var mqReduce = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };
  var mqHover = window.matchMedia ? window.matchMedia("(hover: hover)") : { matches: true };
  function reduced() { return mqReduce.matches; }
  var hasIO = "IntersectionObserver" in window;

  /* ---------------------------------------------------------------- helpers */
  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function el(tag, attrs, children) {
    var n = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      var v = attrs[k];
      if (v === null || v === undefined || v === false) return;
      if (k === "text") n.textContent = v;
      else if (k === "html") n.innerHTML = v;
      else if (k.slice(0, 2) === "on") n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    });
    (children || []).forEach(function (c) { if (c !== null && c !== undefined) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return n;
  }
  function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function name(slug) { return (AG[slug] && AG[slug].name) || slug; }
  function logo(slug) { return AG[slug] ? "assets/img/logos/" + AG[slug].logo : ""; }
  function fmt(v, d) { return typeof v === "number" ? v.toFixed(d) : v; }
  function pct(a, b) { return b ? (100 * a / b).toFixed(1) : "0.0"; }
  function pad2(n) { return n < 10 ? "0" + n : String(n); }
  function taskLabel(t) { return t === "v2c" ? "V2C" : "IT2C"; }
  function store(k, v) { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (e) { return null; } return null; }
  function playSafe(v) { try { var p = v.play(); if (p && p.catch) p.catch(function () {}); } catch (e) {} }
  function smooth() { return reduced() ? "auto" : "smooth"; }
  function setPressed(group, v) {
    $$("button", group).forEach(function (b) {
      var on = b.getAttribute("data-v") === v;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }
  function segmented(group, onChange) {
    group.addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (!b || b.disabled || !group.contains(b)) return;
      setPressed(group, b.getAttribute("data-v"));
      onChange(b.getAttribute("data-v"));
    });
  }
  function makeSeg(options, value, onChange, label, small) {
    var g = el("div", { class: "segmented" + (small ? " small" : ""), role: "group", "aria-label": label });
    options.forEach(function (o) { g.appendChild(el("button", { type: "button", "data-v": o[0], text: o[1] })); });
    setPressed(g, value);
    segmented(g, onChange);
    return g;
  }
  function scenes() { return S.scenes || []; }
  function sceneById(id) { return scenes().filter(function (s) { return s.case_id === id; })[0]; }
  function rate(sc) { return sc ? sc.rubric[0] / sc.rubric[1] : 0; }
  function agentsByScore(s) {
    return s.agents.slice().sort(function (a, b) { return rate(s.score[b]) - rate(s.score[a]); });
  }

  /* ---------------------------------------------------------------- theme */
  var root = document.documentElement;
  var themeBtn = $("#theme-toggle");
  function currentTheme() { return root.getAttribute("data-theme") === "dark" ? "dark" : "light"; }   /* light by default */
  function syncThemeBtn() {
    if (!themeBtn) return;
    var dark = currentTheme() === "dark";
    themeBtn.setAttribute("aria-label", dark ? "Switch to light theme" : "Switch to dark theme");
    themeBtn.setAttribute("aria-pressed", dark ? "true" : "false");
  }
  if (themeBtn) {
    syncThemeBtn();
    themeBtn.addEventListener("click", function () {
      var next = currentTheme() === "dark" ? "light" : "dark";
      root.setAttribute("data-theme", next);
      store("dm-theme", next);
      syncThemeBtn();
    });
  }

  /* ---------------------------------------------------------------- header: static, menu below 860 px */
  var nav = $("#site-nav");
  var menuBtn = $("#menu-btn");
  function setMenu(open) {
    if (!menuBtn || !nav) return;
    nav.classList.toggle("open", open);
    menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
    menuBtn.setAttribute("aria-label", open ? "Close section menu" : "Open section menu");
  }
  if (menuBtn) {
    menuBtn.addEventListener("click", function () { setMenu(!nav.classList.contains("open")); });
    $$("a", nav).forEach(function (a) { a.addEventListener("click", function () { setMenu(false); }); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && nav.classList.contains("open")) { setMenu(false); menuBtn.focus(); } });
    document.addEventListener("click", function (e) { if (nav.classList.contains("open") && !nav.contains(e.target) && !menuBtn.contains(e.target)) setMenu(false); });
  }

  /* ---------------------------------------------------------------- "Meet DriveMirror" film: starts at 25 % volume (it has
     background music); the player's own volume control still goes up to 100 % */
  var FILM_VOLUME = 0.25;
  (function () { var v = $("#intro-player"); if (v) v.volume = FILM_VOLUME; })();

  /* ---------------------------------------------------------------- film captions (from assets/data/captions.js, not a
     <track> file, so they also show when the page is opened from file://) */
  (function () {
    var v = $("#intro-player"), cues = window.DM_CAPTIONS && window.DM_CAPTIONS.overview;
    if (!v || !cues || !v.addTextTrack || !window.VTTCue) return;
    var tr = v.addTextTrack("captions", "English", "en");
    cues.forEach(function (caption, index) {
      var cue = new VTTCue(caption[0], caption[1], caption[2]);
      if (index === 0) cue.line = 1;
      tr.addCue(cue);
    });
    tr.mode = "showing";
  })();

  /* Dialog and novel-view videos autoplay only on wide screens without data saver; elsewhere they wait for Play. */
  function autoplayOK() {
    if (reduced()) return false;
    if (window.matchMedia && window.matchMedia("(max-width: 760px)").matches) return false;
    return !(navigator.connection && navigator.connection.saveData);
  }
  /* ---------------------------------------------------------------- hero rise-in */
  function heroRise() {
    if (reduced()) return;
    $$(".hero > *").forEach(function (node, index) {
      if (!node.animate) return;
      node.animate([{ opacity: 0, transform: "translateY(16px)" }, { opacity: 1, transform: "none" }],
        { duration: 800, delay: (index + 1) * 80, easing: EASE, fill: "backwards" });
    });
  }

  /* ---------------------------------------------------------------- reveal on scroll: scene cards only (hero rise-in,
     growing bars and hover motion carry the rest) */
  function initReveal(scope) {
    var nodes = $$(".scene-card", scope).filter(function (n) { return !n._rv; });
    if (reduced() || !hasIO) return;
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (!en.isIntersecting) return;
        var n = en.target;
        io.unobserve(n);
        n.classList.add("rv-in");
        n.classList.remove("rv-pending");
        var d = parseInt(n.style.getPropertyValue("--rv-delay"), 10) || 0;
        setTimeout(function () { n.classList.remove("rv-in"); n.style.removeProperty("--rv-delay"); }, 850 + d);
      });
    }, { threshold: 0.15, rootMargin: "0px 0px -8% 0px" });
    nodes.forEach(function (n, i) {
      n._rv = true;
      n.style.setProperty("--rv-delay", Math.min(i % 3, 5) * 80 + "ms");
      var r = n.getBoundingClientRect();
      if (r.bottom < 0) return;            /* already scrolled past (deep link): leave visible */
      n.classList.add("rv-pending");
      io.observe(n);
    });
  }

  /* ---------------------------------------------------------------- bars that grow (on entry, then after every render) */
  var barIO = hasIO ? new IntersectionObserver(function (entries) {
    entries.forEach(function (en) {
      if (!en.isIntersecting) return;
      var c = en.target;
      barIO.unobserve(c);
      c._seen = true;
      c.classList.remove("bars-pending");
      c.classList.add("bars-grow");
    });
  }, { threshold: 0.2, rootMargin: "0px 0px -24px 0px" }) : null;
  function growBars(container) {
    if (!container || reduced() || !barIO) return;
    if (container._seen) {
      container.classList.remove("bars-grow");
      void container.offsetWidth;
      container.classList.add("bars-grow");
      return;
    }
    if (!container._watch) { container._watch = true; container.classList.add("bars-pending"); barIO.observe(container); }
  }
  function barDelay(i) { return Math.min(i, 6) * 35 + "ms"; }

  /* ---------------------------------------------------------------- lightbox for figures */
  var lb = $("#lightbox");
  function openLightbox(src, alt, caption) {
    if (!lb || !lb.showModal) { window.open(src, "_blank"); return; }
    var img = $("img", lb);
    img.src = src; img.alt = alt || "";
    $("#lightbox-cap").textContent = caption || "";
    lb.showModal();
    lb.scrollTop = 0;
  }
  function zoomable(img, caption) {
    img.tabIndex = 0;
    img.setAttribute("role", "button");
    img.setAttribute("aria-label", "Enlarge: " + (img.alt || "figure"));
    function open() { openLightbox(img.currentSrc || img.src, img.alt, caption || ""); }
    img.addEventListener("click", open);
    img.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
  }
  if (lb) {
    $("#lightbox-close").addEventListener("click", function () { lb.close(); });
    lb.addEventListener("click", function (e) { if (e.target === lb) { var r = lb.getBoundingClientRect(); if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) lb.close(); } });
  }
  $$(".fig img").forEach(function (img) {
    var fc = img.closest("figure") && $("figcaption", img.closest("figure"));
    zoomable(img, fc ? fc.textContent : "");
  });

  /* ---------------------------------------------------------------- copy BibTeX */
  var copyBtn = $("#copy-bib");
  if (copyBtn) copyBtn.addEventListener("click", function () {
    var pre = $("#bibtex"), label = $(".copy-label", copyBtn), status = $("#copy-status");
    var text = pre.textContent;
    function done(ok) {
      label.textContent = ok ? "Copied ✓" : "Press Ctrl+C";
      copyBtn.classList.toggle("copied", ok);
      if (status) status.textContent = ok ? "BibTeX copied to the clipboard." : "Select the entry and copy it.";
      setTimeout(function () { label.textContent = "Copy BibTeX"; copyBtn.classList.remove("copied"); }, 1600);
    }
    function fallback() {
      var r = document.createRange(); r.selectNodeContents(pre);
      var s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      done(ok);
    }
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(function () { done(true); }, fallback);
    else fallback();
  });

  /* ---------------------------------------------------------------- static tables */
  function fillTable(id, head, rows, opts) {
    var t = document.getElementById(id);
    if (!t) return;
    opts = opts || {};
    var left = opts.left || [];
    var thead = el("thead", null, [el("tr", null, head.map(function (h, i) { return el("th", { scope: "col", class: left.indexOf(i) >= 0 ? "l" : null, html: h }); }))]);
    var tbody = el("tbody");
    rows.forEach(function (r, ri) {
      var cls = opts.rowClass ? opts.rowClass(ri) : null;
      tbody.appendChild(el("tr", { class: cls }, r.map(function (c, i) {
        return el(i === 0 ? "th" : "td", { scope: i === 0 ? "row" : null, class: left.indexOf(i) >= 0 ? "l" : null, html: String(c) });
      })));
    });
    t.innerHTML = "";
    t.appendChild(thead); t.appendChild(tbody);
  }
  function thousands(n) { return Math.round(n).toLocaleString("en-US"); }
  /* Card 1 in the benchmark section: fidelity rubrics by category over both tasks (bar list). */
  if (P.fidelity_counts && $("#bank-bars")) {
    var cats = P.fidelity_counts.filter(function (r) { return r.label !== "Total"; });
    var tot = P.fidelity_counts.filter(function (r) { return r.label === "Total"; })[0];
    var segs = ["var(--seg1)", "var(--seg2)", "var(--seg3)"];
    var rowsB = [];
    cats.forEach(function (r, i) {
      [["V2C", 0], ["IT2C", 2]].forEach(function (t) { rowsB.push({ cat: r.label, task: t[0], n: r.values[t[1]], cp: r.values[t[1] + 1], seg: segs[i % 3] }); });
    });
    var maxCat = Math.max.apply(null, rowsB.map(function (x) { return x.n; }));
    var barsBox = $("#bank-bars");
    rowsB.forEach(function (x, i) {
      barsBox.appendChild(el("div", { role: "listitem", "aria-label": x.cat + ", " + x.task + ": " + thousands(x.n) + " rubrics with " + thousands(x.cp) + " checkpoints" }, [
        el("span", { class: "cat-l", "aria-hidden": "true", html: "<span>" + esc(x.cat) + " &middot; " + x.task + "</span><small>" + thousands(x.cp) + " checkpoints</small>" }),
        el("i", { "aria-hidden": "true", html: "<span class='bar-fill' style='--portion:" + (x.n / maxCat).toFixed(4) + ";--segment:" + x.seg + ";--bar-delay:" + barDelay(i) + "'></span>" }),
        el("b", { "aria-hidden": "true", text: thousands(x.n) })
      ]));
    });
    if (tot) {
      $("#bank-total").textContent = thousands(tot.values[0] + tot.values[2]);
      $("#bank-split").textContent = thousands(tot.values[0]) + " V2C, " + thousands(tot.values[2]) + " IT2C";
      $("#bank-cp").textContent = thousands(tot.values[1] + tot.values[3]);
    }
    growBars(barsBox);
  }
  /* Card 2: one IT2C description, verbatim. */
  (function () {
    var pre = $("#bench-prompt");
    var sc = (window.DM_SCENES && window.DM_SCENES.scenes || []).filter(function (s) { return s.case_id === "it2c_089"; })[0];
    if (pre && sc && sc.description) pre.textContent = sc.description;
  })();
  if (P.comparison) {
    var mark = { yes: '<span class="check-yes" aria-label="yes">&#10003;</span>', no: '<span class="check-no" aria-label="no">&times;</span>', partial: '<span class="check-part" aria-label="partial">&#9675;</span>' };
    fillTable("comparison-table", ["Benchmark", "Input", "4D", "Motion", "Interaction", "Traffic", "Code"],
      P.comparison.map(function (r) { return [esc(r.benchmark), esc(r.input)].concat(r.flags.map(function (f) { return mark[f] || esc(f); })); }),
      { rowClass: function (i) { return P.comparison[i].benchmark === "DriveMirror" ? "dm-row" : null; } });
  }
  if (P.taxonomy) {
    fillTable("taxonomy-table", ["ID", "Sub-dimension", "Requirement focus"],
      P.taxonomy.map(function (r) { return ["<span class='mono'>" + esc(r.id) + "</span>", esc(r.name), esc(r.focus)]; }), { left: [1, 2] });
  }
  if (P.plaus_questions) {
    fillTable("questions-table", ["ID", "Question", "V2C scenes", "V2C pass", "IT2C scenes", "IT2C pass"],
      P.plaus_questions.map(function (q) { return ["<span class='mono'>" + esc(q.id) + "</span>", esc(q.question), q.v2c[0], fmt(q.v2c[1], 1), q.it2c[0], fmt(q.it2c[1], 1)]; }), { left: [1] });
  }
  function tripleTable(id, rows, digits, labelHead) {
    var cols = [0, 1, 2, 3, 4, 5];
    var best = cols.map(function (c) { return Math.max.apply(null, rows.map(function (r) { return r.values[c]; })); });
    fillTable(id, [labelHead, "V2C Rubric", "V2C CP", "V2C Plaus.", "IT2C Rubric", "IT2C CP", "IT2C Plaus."],
      rows.map(function (r) { return [esc(r.label)].concat(cols.map(function (c) { var s = fmt(r.values[c], digits); return r.values[c] === best[c] ? "<b class='best'>" + s + "</b>" : s; })); }));
  }
  if (P.judge_pearson) {
    fillTable("judge-pearson", ["Judge pair", "V2C Rubric", "V2C CP", "V2C Plaus.", "IT2C Rubric", "IT2C CP", "IT2C Plaus."],
      P.judge_pearson.map(function (r) { return [esc(r.label)].concat(r.values.map(function (v) { return fmt(v, 3); })); }), { left: [0] });
  }
  if (P.judge_human && $("#judge-human")) {
    (function () {
      var box = $("#judge-human"), lo = 0.90, hi = 1.00;
      var judges = P.judge_human.filter(function (r) { return !/rater/i.test(r.label); });
      var ref = P.judge_human.filter(function (r) { return /rater/i.test(r.label); })[0];
      function pos(v) { return (100 * (v - lo) / (hi - lo)).toFixed(2) + "%"; }
      [["V2C", 0, 1], ["IT2C", 2, 3]].forEach(function (t) {
        var panel = el("div", { class: "agree-panel" });
        panel.appendChild(el("p", { class: "agree-h", html: "<b>" + t[0] + "</b> &rho; with humans" }));
        var rows = el("div", { class: "agree-rows", style: "--ref:" + pos(ref.values[t[1]]) });
        judges.forEach(function (r) {
          var main = r.label === "GPT-6.1 Sol";
          rows.appendChild(el("div", { class: "agree-row" + (main ? " main" : "") }, [
            el("span", { class: "nm", html: esc(r.label) + (main ? " <small>main judge</small>" : "") }),
            el("span", { class: "agree-track" }, [el("i", { style: "left:" + pos(r.values[t[1]]) })]),
            el("span", { class: "val", html: fmt(r.values[t[1]], 3) + "<small>" + fmt(r.values[t[2]], 1) + "% votes</small>" })
          ]));
        });
        rows.appendChild(el("div", { class: "agree-row ref" }, [
          el("span", { class: "nm", text: "Rater vs. rater" }),
          el("span", { class: "agree-track" }, [el("i", { style: "left:" + pos(ref.values[t[1]]) })]),
          el("span", { class: "val", html: fmt(ref.values[t[1]], 3) + "<small>" + fmt(ref.values[t[2]], 1) + "% votes</small>" })
        ]));
        rows.appendChild(el("div", { class: "agree-axis", "aria-hidden": "true", html: "<span></span><span><i style='left:0'>0.90</i><i style='left:50%'>0.95</i><i style='left:100%'>1.00</i></span><span></span>" }));
        panel.appendChild(rows);
        box.appendChild(panel);
      });
      box.appendChild(el("p", { class: "micro", text: "Dot, Spearman \u03c1 of a judge with the human ranking. Dashed line, agreement between the two raters. The filled blue dot is the main judge, GPT-6.1 Sol." }));
    })();
  }
  if (P.ablation_harness) tripleTable("abl-harness", P.ablation_harness, 1, "Harness");
  if (P.ablation_effort) tripleTable("abl-effort", P.ablation_effort, 1, "Effort");

  /* ---------------------------------------------------------------- leaderboard */
  var COLS = {
    rubric: { label: "Rubric", unit: "%", up: true, d: 1 }, cp: { label: "CP", unit: "%", up: true, d: 1 },
    plaus: { label: "Plausibility", unit: "%", up: true, d: 1 }, cd: { label: "CD", unit: "m", up: false, d: 2 },
    absrel: { label: "AbsRel", unit: "%", up: false, d: 1 }, delta1: { label: "&delta;<sub>1</sub>", unit: "%", up: true, d: 1 },
    fid: { label: "FID", unit: "", up: false, d: 1 }, fvd: { label: "FVD", unit: "", up: false, d: 1 },
    ade: { label: "ADE", unit: "m", up: false, d: 2 }, fde: { label: "FDE", unit: "m", up: false, d: 2 },
    turns: { label: "Turns", unit: "", up: null, d: 1 }, tokens: { label: "Tokens (K)", unit: "", up: null, d: 1 },
    tools: { label: "Tools", unit: "", up: null, d: 1 }
  };
  var VIEWS = {
    fid: [["Fidelity", ["rubric", "cp"]]],
    plaus: [["Plausibility", ["plaus"]]],
    geo: [["Geometry vs. LiDAR", ["cd", "absrel", "delta1"]]],
    app: [["Appearance", ["fid", "fvd"]]],
    traj: [["Ego trajectory", ["ade", "fde"]]],
    use: [["Usage per clip", ["turns", "tokens", "tools"]]]
  };
  function viewCols(g) { return VIEWS[g].reduce(function (a, x) { return a.concat(x[1]); }, []); }
  /* default sort of a view: its first column, best value first */
  function defaultSort(g) { var c = viewCols(g)[0]; lbState.sort = c; lbState.dir = COLS[c].up === false ? 1 : -1; }
  var lbState = { task: "v2c", group: "fid", sort: "rubric", dir: -1, q: "" };
  function renderLeaderboard() {
    var t = $("#lb-table");
    if (!t || !MAIN) return;
    var task = MAIN[lbState.task];
    var marks = {};
    (task.notes || []).forEach(function (n) { marks[n.agent + "|" + n.column] = true; });
    var cols = viewCols(lbState.group);
    var all = task.rows.map(function (r, i) { return { agent: r.agent, v: r.values, rank: i + 1 }; });
    var bests = {}, maxes = {};
    cols.forEach(function (c) {
      maxes[c] = Math.max.apply(null, all.map(function (r) { return r.v[c]; }));
      if (COLS[c].up === null) return;
      var vals = all.map(function (r) { return r.v[c]; });
      bests[c] = COLS[c].up ? Math.max.apply(null, vals) : Math.min.apply(null, vals);
    });
    var q = lbState.q.trim().toLowerCase();
    var rows = all.filter(function (r) {
      if (!q) return true;
      var a = AG[r.agent] || {};
      return (name(r.agent) + " " + (a.vendor || "")).toLowerCase().indexOf(q) >= 0;
    });
    var sk = lbState.sort;
    rows.sort(function (a, b) {
      var d = sk === "model" ? name(a.agent).localeCompare(name(b.agent)) * lbState.dir : (a.v[sk] - b.v[sk]) * lbState.dir;
      return d !== 0 ? d : a.rank - b.rank;
    });
    function sortBtn(key, html, firstDir) {
      var b = el("button", { type: "button", html: html + (sk === key ? " <span class='sort-ind' aria-hidden='true'>" + (lbState.dir < 0 ? "&#9662;" : "&#9652;") + "</span>" : "") });
      b.addEventListener("click", function () {
        if (lbState.sort === key) lbState.dir = -lbState.dir;
        else { lbState.sort = key; lbState.dir = firstDir; }
        renderLeaderboard();
      });
      return b;
    }
    function sortAttr(key) { return sk === key ? (lbState.dir < 0 ? "descending" : "ascending") : null; }
    var grp = el("tr", { class: "grp" });
    grp.appendChild(el("th", { scope: "col", class: "rank", rowspan: "2", text: "#" }));
    var mth = el("th", { scope: "col", class: "model", rowspan: "2", "aria-sort": sortAttr("model") });
    mth.appendChild(sortBtn("model", "Agent system", 1));
    grp.appendChild(mth);
    var head = el("tr");
    VIEWS[lbState.group].forEach(function (g) {
      grp.appendChild(el("th", { scope: "colgroup", colspan: String(g[1].length), class: "l-start", html: "<span>" + esc(g[0]) + "</span>" }));
      g[1].forEach(function (c, i) {
        var meta = COLS[c];
        var arrow = meta.up === true ? " <span class='dir' title='higher is better'>&uarr;</span>" : meta.up === false ? " <span class='dir' title='lower is better'>&darr;</span>" : "";
        var th = el("th", { scope: "col", class: i === 0 ? "l-start" : null, "aria-sort": sortAttr(c) });
        th.appendChild(sortBtn(c, meta.label + (meta.unit ? " <span class='dir'>(" + meta.unit + ")</span>" : "") + arrow, meta.up === false ? 1 : -1));
        head.appendChild(th);
      });
    });
    var tbody = el("tbody");
    rows.forEach(function (r, i) {
      var a = AG[r.agent] || { name: r.agent, vendor: "", harness: "" };
      var tr = el("tr", { class: r.rank === 1 ? "top-model" : null });
      tr.appendChild(el("td", { class: "rank", text: pad2(r.rank) }));
      tr.appendChild(el("td", { class: "model", html: "<div class='model-cell'><img src='" + logo(r.agent) + "' alt='' width='22' height='22'><span><span class='nm'>" + esc(a.name) + "</span><span class='sub'>" + esc(a.vendor) + " &middot; " + esc(a.harness) + "</span></span></div>" }));
      VIEWS[lbState.group].forEach(function (g) {
        g[1].forEach(function (c, ci) {
          var meta = COLS[c], val = r.v[c];
          var s = fmt(val, meta.d);
          var isBest = bests[c] === val;
          if (marks[r.agent + "|" + c]) s += "<sup class='fn' title='See the note below the table'>*</sup>";
          /* every column gets a bar; its length is relative to the largest value in the column */
          var w = maxes[c] > 0 ? Math.max(2, 100 * val / maxes[c]) : 0;
          s = "<span class='score-meter" + (meta.up === false ? " low-better" : "") + "'><span class='bar-fill' style='--value:" + w.toFixed(1) + "%;--bar-delay:" + barDelay(i) + "'></span>" + (isBest ? "<b class='best'>" + s + "</b>" : "<span>" + s + "</span>") + "</span>";
          tr.appendChild(el("td", { class: ci === 0 ? "l-start" : null, html: s }));
        });
      });
      tbody.appendChild(tr);
    });
    if (!rows.length) tbody.appendChild(el("tr", { class: "empty-row" }, [el("td", { colspan: String(cols.length + 2), text: "No model matches your search." })]));
    t.innerHTML = "";
    t.appendChild(el("caption", { class: "sr-only", text: taskLabel(lbState.task) + " leaderboard, " + VIEWS[lbState.group].map(function (g) { return g[0]; }).join(" and ") }));
    t.appendChild(el("thead", null, [grp, head]));
    t.appendChild(tbody);
    var fn = $("#lb-notes");
    if (fn) {
      var ns = task.notes || [];
      fn.hidden = !ns.length;
      fn.innerHTML = ns.length ? "* " + ns.map(function (n) { return esc(n.text); }).join(" ") + (task.footnote ? " " + esc(task.footnote) : "") : "";
    }
    growBars(t.parentElement);
  }
  function setTask(v) {
    lbState.task = v;
    var lt = $("#lb-task"), et = $("#ex-task");
    if (lt) setPressed(lt, v);
    if (et) setPressed(et, v);
    var trajBtn = $("#lb-group button[data-v=traj]");
    if (trajBtn) {
      trajBtn.disabled = v === "it2c";
      trajBtn.title = v === "it2c" ? "The ego trajectory is given in IT2C, so ADE/FDE are reported for V2C only" : "";
    }
    if (v === "it2c" && lbState.group === "traj") { lbState.group = "fid"; setPressed($("#lb-group"), "fid"); }
    if (lbState.sort !== "model" && viewCols(lbState.group).indexOf(lbState.sort) < 0) defaultSort(lbState.group);
    renderLeaderboard();
    renderExplorer();
  }
  if ($("#lb-task")) {
    segmented($("#lb-task"), setTask);
    segmented($("#lb-group"), function (v) {
      lbState.group = v;
      defaultSort(v);                                     /* switching view resets the sort */
      renderLeaderboard();
    });
    $("#lb-search").addEventListener("input", function () { lbState.q = this.value; renderLeaderboard(); });
    renderLeaderboard();
  }

  /* ---------------------------------------------------------------- explorer: breakdowns and reference measures */
  var CAT_LABELS = ["Basic rubrics", "Static rubrics", "Dynamic rubrics", "Basic checkpoints", "Static checkpoints", "Dynamic checkpoints",
    "Collision", "Topology", "Motion", "PhysicalAI-AV clips", "NAVSIM clips", "nuScenes clips"];
  var CAT_NOTES = [
    "Fidelity rubric pass rate (%) by rubric category, from the supplementary breakdown.",
    "Fidelity checkpoint pass rate (%) by category, from the supplementary breakdown.",
    "Plausibility rubric pass rate (%) by question category, from the supplementary breakdown.",
    "Fidelity rubric pass rate (%) on the clips from each source, from the supplementary breakdown."
  ];
  var EX_ITEMS = [];
  [["Fidelity rubrics", "fid", [0, 1, 2]], ["Fidelity checkpoints", "fid", [3, 4, 5]], ["Plausibility", "plaus", [6, 7, 8]], ["By data source", "src", [9, 10, 11]]].forEach(function (g, gi) {
    g[2].forEach(function (i) { EX_ITEMS.push({ key: "cat" + i, grp: g[0], seg: g[1], label: CAT_LABELS[i], kind: "cat", idx: i, note: CAT_NOTES[gi] }); });
  });
  [["cd", "Chamfer distance", "m"], ["absrel", "AbsRel", "%"], ["delta1", "δ₁ depth accuracy", "%"], ["fid", "FID", ""], ["fvd", "FVD", ""], ["ade", "Ego ADE", "m"], ["fde", "Ego FDE", "m"]].forEach(function (m) {
    EX_ITEMS.push({ key: "m_" + m[0], grp: "Reference measures", seg: "ref", label: m[1], kind: "metric", col: m[0], unit: m[2], v2cOnly: m[0] === "ade" || m[0] === "fde" });
  });
  /* Right-hand count for each list item: rubrics / checkpoints per category (rubric bank), plausibility
     rubrics per question category, clips per source; reference measures show their unit. */
  var PLAUS_SECTION = { 6: /^Collision/i, 7: /^Road topology/i, 8: /^Motion/i };
  function exCount(it, task) {
    if (it.kind === "metric") return it.unit;
    var ti = task === "v2c" ? 0 : 2;
    var fc = (P.fidelity_counts || []).filter(function (r) { return r.label !== "Total"; });
    if (it.idx <= 2 && fc[it.idx]) return thousands(fc[it.idx].values[ti]);
    if (it.idx <= 5 && fc[it.idx - 3]) return thousands(fc[it.idx - 3].values[ti + 1]);
    return "";   /* plausibility and source items show no count; only fidelity counts and reference units */
  }
  var exState = { key: "cat0", seg: "fid", mode: "bars" };
  function exItem() { return EX_ITEMS.filter(function (x) { return x.key === exState.key; })[0]; }
  function niceMax(v) { var p = Math.pow(10, Math.floor(Math.log10(v))); var m = v / p; return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p; }
  function exData(it) {
    var task = lbState.task;
    if (it.kind === "cat") {
      return (P.categories || []).filter(function (r) { return r.task === taskLabel(task); }).map(function (r) { return { agent: r.agent, v: r.values[it.idx] }; });
    }
    return MAIN[task].rows.map(function (r) { return { agent: r.agent, v: r.values[it.col] }; });
  }
  function renderExplorerList() {
    var list = $("#ex-list"), sel = $("#ex-select");
    if (!list) return;
    list.innerHTML = ""; sel.innerHTML = "";
    var lastGrp = null, og = null;
    var g = $("#ex-group");
    if (g) setPressed(g, exState.seg);
    EX_ITEMS.forEach(function (it) {
      var off = it.v2cOnly && lbState.task === "it2c";
      if (it.grp !== lastGrp) {
        og = el("optgroup", { label: it.grp }); sel.appendChild(og);
        lastGrp = it.grp;
      }
      og.appendChild(el("option", { value: it.key, disabled: off ? true : null, text: it.label + (it.kind === "metric" ? (COLS[it.col].up ? " (higher is better)" : " (lower is better)") : "") }));
      if (it.seg !== exState.seg || off) return;      /* the list shows one group (6 items or fewer); IT2C hides ego ADE/FDE */
      var meta = exCount(it, lbState.task);
      var b = el("button", { type: "button", class: it.key === exState.key ? "active" : null, "aria-pressed": it.key === exState.key ? "true" : "false",
        title: it.kind === "metric" ? (COLS[it.col].up ? "Higher is better" : "Lower is better") : null,
        html: "<span>" + esc(it.label) + "</span><small>" + esc(meta) + "</small>" });
      b.addEventListener("click", function () { exState.key = it.key; renderExplorer(); });
      list.appendChild(b);
    });
    sel.value = exState.key;
  }
  function scatterSvg(task, key) {
    var meta = COLS[key];
    var rows = MAIN[task].rows;
    var W = 640, H = 360, l = 54, r = 22, t = 18, b = 46;
    var xs = rows.map(function (d) { return d.values.rubric; }), ys = rows.map(function (d) { return d.values[key]; });
    var x0 = Math.floor(Math.min.apply(null, xs) / 10) * 10, x1 = Math.ceil(Math.max.apply(null, xs) / 10) * 10;
    var y1 = niceMax(Math.max.apply(null, ys)), y0 = 0;
    function X(v) { return l + (W - l - r) * (v - x0) / (x1 - x0); }
    function Y(v) { return t + (H - t - b) * (1 - (v - y0) / (y1 - y0)); }
    var label = meta.label.replace(/<[^>]+>/g, "").replace("&delta;", "δ");
    var out = "<svg class='scatter' viewBox='0 0 " + W + " " + H + "' role='img' aria-label='Fidelity rubric pass rate versus " + esc(label) + ", one dot per agent'>";
    for (var g = 0; g <= 4; g++) {
      var gy = Y(y0 + (y1 - y0) * g / 4);
      out += "<line class='gridline' x1='" + l + "' x2='" + (W - r) + "' y1='" + gy + "' y2='" + gy + "'/><text x='" + (l - 10) + "' y='" + (gy + 4) + "' text-anchor='end'>" + +((y1 - y0) * g / 4).toFixed(y1 < 5 ? 2 : 0) + "</text>";
    }
    for (var xv = x0; xv <= x1; xv += 10) out += "<text x='" + X(xv) + "' y='" + (H - b + 20) + "' text-anchor='middle'>" + xv + "</text>";
    out += "<text class='axis' x='" + ((l + W - r) / 2) + "' y='" + (H - 6) + "' text-anchor='middle'>Fidelity rubric pass rate (%)</text>";
    out += "<text class='axis' x='14' y='" + ((t + H - b) / 2) + "' text-anchor='middle' transform='rotate(-90 14 " + ((t + H - b) / 2) + ")'>" + esc(label) + (meta.unit ? " (" + meta.unit + ")" : "") + "</text>";
    /* least-squares trend line */
    var n = rows.length, mx = 0, my = 0, sxy = 0, sxx = 0;
    rows.forEach(function (d) { mx += d.values.rubric / n; my += d.values[key] / n; });
    rows.forEach(function (d) { sxy += (d.values.rubric - mx) * (d.values[key] - my); sxx += (d.values.rubric - mx) * (d.values.rubric - mx); });
    var k = sxx ? sxy / sxx : 0, c0 = my - k * mx;
    function clampY(v) { return Math.max(y0, Math.min(y1, v)); }
    out += "<line class='trend' x1='" + X(x0) + "' x2='" + X(x1) + "' y1='" + Y(clampY(c0 + k * x0)).toFixed(1) + "' y2='" + Y(clampY(c0 + k * x1)).toFixed(1) + "'/>";
    rows.slice().sort(function (a, c) { return a.values.rubric - c.values.rubric; }).forEach(function (d) {
      var cx = X(d.values.rubric), cy = Y(d.values[key]);
      var tip = esc(name(d.agent)) + "|Rubric " + fmt(d.values.rubric, 1) + "% · " + esc(label) + " " + fmt(d.values[key], meta.d) + (meta.unit ? " " + esc(meta.unit) : "");
      out += "<g class='dot' tabindex='0' role='button' data-tip='" + tip + "' data-x='" + cx.toFixed(1) + "' data-y='" + cy.toFixed(1) + "' transform='translate(" + cx.toFixed(1) + " " + cy.toFixed(1) + ")' aria-label='" + tip.replace("|", ", ") + "'>" +
        "<circle r='11'/><image href='" + logo(d.agent) + "' x='-7' y='-7' width='14' height='14'/></g>";
    });
    return out + "</svg>";
  }
  function wireScatter(box) {
    var svg = box.querySelector("svg"), tipEl = el("div", { class: "scatter-tip", role: "status" }), pinned = null;
    var dots = Array.prototype.slice.call(svg.querySelectorAll(".dot"));
    box.appendChild(tipEl);
    function show(g) {
      var parts = g.getAttribute("data-tip").split("|"), vb = svg.viewBox.baseVal, rc = svg.getBoundingClientRect(), sc = rc.width / vb.width;
      tipEl.innerHTML = "<b>" + parts[0] + "</b><span>" + parts[1] + "</span>";
      var px = +g.getAttribute("data-x") * sc, bw = box.clientWidth;
      tipEl.style.left = px + "px";
      tipEl.style.setProperty("--tx", px > bw - 130 ? "-100%" : px < 130 ? "0%" : "-50%");
      tipEl.style.top = (+g.getAttribute("data-y") * sc) + "px";
      tipEl.classList.add("on");
      dots.forEach(function (o) { o.classList.toggle("sel", o === g); });
    }
    function hide() {
      if (pinned) { show(pinned); return; }
      tipEl.classList.remove("on");
      dots.forEach(function (o) { o.classList.remove("sel"); });
    }
    dots.forEach(function (g) {
      g.addEventListener("mouseenter", function () { show(g); });
      g.addEventListener("mouseleave", hide);
      g.addEventListener("focus", function () { show(g); });
      g.addEventListener("blur", hide);
      g.addEventListener("click", function (e) { e.stopPropagation(); pinned = pinned === g ? null : g; if (pinned) show(g); else hide(); });
      g.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); g.dispatchEvent(new MouseEvent("click")); } });
    });
    svg.addEventListener("click", function () { pinned = null; hide(); });
  }
  function renderExplorer() {
    var card = $("#ex-chart");
    if (!card || !MAIN) return;
    var it = exItem();
    if (!it || (it.v2cOnly && lbState.task === "it2c")) { exState.key = "m_cd"; it = exItem(); }
    exState.seg = it.seg;
    renderExplorerList();
    var up = it.kind === "cat" ? true : COLS[it.col].up;
    var d = it.kind === "cat" ? 1 : COLS[it.col].d;
    var data = exData(it).sort(function (a, b) { return up ? b.v - a.v : a.v - b.v; });
    var max = it.kind === "cat" ? 100 : niceMax(Math.max.apply(null, data.map(function (x) { return x.v; })));
    var right = it.kind === "cat" ? "Pass rate / 100 &middot; higher is better" : (it.unit ? esc(it.unit) + " &middot; " : "") + (up ? "higher is better" : "lower is better: the shortest bar wins");
    card.innerHTML = "";
    var headEl = el("div", { class: "chart-heading" }, [
      el("div", null, [el("h4", { text: it.label }), el("p", { text: taskLabel(lbState.task) + " · " + data.length + " agents · " + it.grp })]),
      el("div", { class: "right" }, [el("p", { html: right })])
    ]);
    card.appendChild(headEl);
    if (it.kind === "metric") {
      $(".right", headEl).appendChild(makeSeg([["bars", "Ranking"], ["scatter", "Against fidelity"]], exState.mode, function (v) { exState.mode = v; renderExplorer(); }, "Chart type", true));
    }
    if (it.kind === "metric" && exState.mode === "scatter") {
      var sbox = el("div", { class: "scatter-wrap", html: scatterSvg(lbState.task, it.col) });
      card.appendChild(sbox);
      wireScatter(sbox);
      card.appendChild(el("p", { class: "chart-foot", text: "Each dot is one agent. Hover or click a dot to see the model and its values. The dashed line is a linear fit." }));
      return;
    }
    var rowsBox = el("div", { class: "chart-rows" });
    data.forEach(function (x, i) {
      rowsBox.appendChild(el("div", { class: "chart-row" + (i === 0 ? " first" : "") }, [
        el("span", { class: "nm", html: "<img src='" + logo(x.agent) + "' alt=''>" + esc(name(x.agent)) }),
        el("span", { class: "chart-track", "aria-hidden": "true", html: "<span class='bar-fill' style='--value:" + Math.max(1.5, 100 * x.v / max).toFixed(1) + "%;--bar-delay:" + barDelay(i) + "'></span>" }),
        el("span", { class: "val", text: fmt(x.v, d) })
      ]));
    });
    card.appendChild(rowsBox);
    card.appendChild(el("p", { class: "chart-foot", text: it.kind === "cat" ? it.note : "From the released results (Tab. 2 of the paper). The bar length is relative to the largest value." }));
    growBars(card);
  }
  if ($("#ex-task")) {
    segmented($("#ex-task"), setTask);
    if ($("#ex-group")) segmented($("#ex-group"), function (v) {
      exState.seg = v;
      var first = EX_ITEMS.filter(function (x) { return x.seg === v; })[0];   /* switching group selects its first item */
      if (first) exState.key = first.key;
      renderExplorer();
    });
    $("#ex-select").addEventListener("change", function () { exState.key = this.value; renderExplorer(); });
    renderExplorer();
  }

  /* ---------------------------------------------------------------- hover previews (lazy src) */
  var dlg = $("#scene-dialog");
  function bindPreview(host) {
    var v = $("video[data-src]", host);
    if (!v) return;
    function start() {
      if (reduced() || (dlg && dlg.open)) return;
      if (!v.getAttribute("src")) v.src = v.getAttribute("data-src");
      v.muted = true;
      playSafe(v);
    }
    function stop() { v.pause(); host.classList.remove("playing"); }
    v.addEventListener("playing", function () { host.classList.add("playing"); });
    host.addEventListener("mouseenter", function () { if (mqHover.matches) start(); });
    host.addEventListener("mouseleave", stop);
    host.addEventListener("focus", start);
    host.addEventListener("blur", stop);
  }
  function pauseAllPreviews() { $$(".hero-tile video, .scene-card video").forEach(function (v) { v.pause(); }); $$(".playing").forEach(function (n) { n.classList.remove("playing"); }); }
  $$(".hero-tile").forEach(function (t) {
    bindPreview(t);
    t.addEventListener("click", function () { openScene(t.getAttribute("data-scene"), { agent: t.getAttribute("data-agent"), tab: t.getAttribute("data-tab"), compact: true }); });
  });

  /* ---------------------------------------------------------------- showcase: filters and cards */
  var showState = { kind: "all", source: "all", all: false };
  var SHOW_FIRST = 3;
  var SOURCES = ["PhysicalAI-AV", "NAVSIM", "nuScenes"];
  function filtered(kind, source) {
    return scenes().filter(function (s) {
      var k = kind === "all" || s.task === kind;
      return k && (source === "all" || s.dataset === source);
    });
  }
  function currentList() { return filtered(showState.kind, showState.source); }
  function renderShowcase() {
    var grid = $("#showcase-grid");
    if (!grid) return;
    pauseAllPreviews();
    var kinds = $("#kind-group"), chips = $("#source-chips");
    kinds.innerHTML = "";
    [["all", "All scenes"], ["v2c", "Video-to-code"], ["it2c", "Image + text to code"]].forEach(function (k) {
      var n = filtered(k[0], showState.source).length;
      var b = el("button", { type: "button", class: "kind" + (showState.kind === k[0] ? " active" : ""), "aria-pressed": showState.kind === k[0] ? "true" : "false", html: "<span>" + k[1] + "</span><small>" + n + "</small>" });
      b.addEventListener("click", function () { showState.kind = k[0]; showState.source = "all"; showState.all = false; renderShowcase(); });
      kinds.appendChild(b);
    });
    chips.innerHTML = "";
    [["all", "All sources"]].concat(SOURCES.map(function (s) { return [s, s]; })).forEach(function (c) {
      var n = filtered(showState.kind, c[0]).length;
      var b = el("button", { type: "button", class: "chip" + (showState.source === c[0] ? " active" : ""), "aria-pressed": showState.source === c[0] ? "true" : "false", disabled: n === 0 ? true : null, html: esc(c[1]) + "<small>" + n + "</small>" });
      b.addEventListener("click", function () { showState.source = c[0]; showState.all = false; renderShowcase(); });
      chips.appendChild(b);
    });
    var full = currentList();
    var list = showState.all ? full : full.slice(0, SHOW_FIRST);
    $("#gallery-status").textContent = "Showing " + list.length + " of " + full.length + " scenes";
    grid.innerHTML = "";
    var more = $("#showcase-more");
    if (more) {
      more.hidden = full.length <= SHOW_FIRST;
      more.textContent = showState.all ? "Show fewer scenes" : "Show more scenes (" + (full.length - SHOW_FIRST) + ")";
      more.onclick = function () { showState.all = !showState.all; renderShowcase(); if (!showState.all) $("#showcase").scrollIntoView({ behavior: smooth() }); };
    }
    list.forEach(function (s) {
      var best = agentsByScore(s)[0];
      var sc = s.score[best];
      var card = el("button", { type: "button", class: "hero-tile scene-card rv", "data-scene": s.case_id, "aria-label": s.title + ". " + taskLabel(s.task) + ", " + s.dataset + ". Open the task inputs, agent renders and novel views." });
      card.innerHTML =
        "<img src='assets/img/posters/" + s.case_id + "/reference.webp' alt='' loading='lazy' width='960' height='540'>" +
        "<video muted loop playsinline preload='none' data-src='assets/video/scenes/" + s.case_id + "/reference.mp4' aria-hidden='true'></video>" +
        "<span class='tile-label'><span><small>" + taskLabel(s.task) + " &middot; " + esc(s.dataset) + " &middot; " + esc(name(best)) + " " + pct(sc.rubric[0], sc.rubric[1]) + "%</small><b>" + esc(s.title) + "</b></span><span class='tile-go' aria-hidden='true'>&#8599;</span></span>";
      bindPreview(card);
      card.addEventListener("click", function () { openScene(s.case_id, { compact: true }); });
      grid.appendChild(card);
    });
    initReveal(grid);
  }
  if ($("#showcase-grid")) {
    var nAgents = S.agents ? S.agents.length : 8;
    var nClips = scenes().reduce(function (a, s) { return a + s.agents.length + 1; }, 0);
    var sum = $("#showcase-summary");
    if (sum) sum.textContent = scenes().length + " scenes · " + nAgents + " agents · " + nClips + " clips";
    renderShowcase();
  }

  /* ---------------------------------------------------------------- synced player: one clock for many videos */
  var ICON_PLAY = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M7 5v14l12-7z"/></svg>';
  var ICON_PAUSE = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M6 5h4v14H6zM14 5h4v14h-4z"/></svg>';
  var fsOK = !!(document.fullscreenEnabled || document.webkitFullscreenEnabled);
  function SyncPlayer(opts) {
    var self = this;
    opts = opts || {};
    this.videos = [];
    this.playing = false;
    this.userPaused = false;
    this.rate = 1;
    this.raf = 0;
    this.bar = el("div", { class: "player-bar", role: "group", "aria-label": opts.label || "Playback for all videos" });
    this.btn = el("button", { type: "button", class: "pb-play", "aria-label": "Play all", html: ICON_PLAY });
    this.range = el("input", { type: "range", min: "0", max: "8", step: "0.04", value: "0", "aria-label": "Seek all videos" });
    this.time = el("span", { class: "pb-time", text: "0.00 / 8.00 s" });
    this.bar.appendChild(this.btn);
    this.bar.appendChild(this.range);
    this.bar.appendChild(this.time);
    this.bar.appendChild(makeSeg([["0.5", "0.5×"], ["1", "1×"], ["2", "2×"]], "1", function (v) { self.setRate(parseFloat(v)); }, "Playback speed", true));
    if (opts.stage && fsOK) {
      var fs = el("button", { type: "button", class: "pb-fs", text: "Fullscreen" });
      fs.addEventListener("click", function () {
        var st = opts.stage;
        var cur = document.fullscreenElement || document.webkitFullscreenElement;
        if (cur) (document.exitFullscreen || document.webkitExitFullscreen).call(document);
        else (st.requestFullscreen || st.webkitRequestFullscreen).call(st);
      });
      document.addEventListener("fullscreenchange", function () { fs.textContent = document.fullscreenElement === opts.stage ? "Exit fullscreen" : "Fullscreen"; });
      this.bar.appendChild(fs);
    }
    if (opts.hint) this.bar.appendChild(el("span", { class: "pb-hint", text: opts.hint }));
    this.btn.addEventListener("click", function () {
      if (self.playing) { self.userPaused = true; self.pause(); }
      else { self.userPaused = false; self.play(); }
    });
    this.range.addEventListener("input", function () { self.seek(parseFloat(self.range.value)); });
    this.tick = function () {
      self.sync();
      self.ui();
      if (self.playing) self.raf = window.requestAnimationFrame(self.tick);
    };
  }
  SyncPlayer.prototype.master = function () { return this.videos[0] || null; };
  SyncPlayer.prototype.sync = function () {
    var m = this.master();
    if (!m || m.readyState < 1) return;
    var t = m.currentTime, self = this;
    this.videos.forEach(function (v) {
      if (v === m || v.readyState < 1 || v.seeking) return;
      if (Math.abs(v.currentTime - t) > 0.08) { try { v.currentTime = t; } catch (e) {} }
      if (self.playing && v.paused && !m.paused) playSafe(v);
    });
  };
  SyncPlayer.prototype.ui = function () {
    var m = this.master();
    if (!m) return;
    var dur = isFinite(m.duration) && m.duration > 0 ? m.duration : 8;
    if (this.range.max !== String(dur)) this.range.max = String(dur);
    if (document.activeElement !== this.range) this.range.value = m.currentTime;
    this.time.textContent = m.currentTime.toFixed(2) + " / " + dur.toFixed(2) + " s";
  };
  SyncPlayer.prototype.set = function (videos) {
    var self = this;
    this.pause();
    this.videos = videos.slice();
    this.videos.forEach(function (v) { v.playbackRate = self.rate; });
    var m = this.master();
    if (m) {
      m.addEventListener("loadedmetadata", function () { self.ui(); });
      m.addEventListener("timeupdate", function () { if (!self.playing) self.ui(); });
    }
  };
  SyncPlayer.prototype.add = function (v) {
    var m = this.master();
    v.playbackRate = this.rate;
    this.videos.push(v);
    if (this.playing) hydrate(v);
    if (m && v !== m) { try { v.currentTime = m.currentTime; } catch (e) {} }
    if (this.playing) playSafe(v);
  };
  SyncPlayer.prototype.remove = function (v) { v.pause(); this.videos = this.videos.filter(function (x) { return x !== v; }); };
  SyncPlayer.prototype.play = function () {
    var m = this.master();
    if (!m) return;
    this.videos.forEach(hydrate);
    this.playing = true;
    if (this.onplay) { var cb = this.onplay; this.onplay = null; cb(); }
    var t = m.currentTime;
    this.videos.forEach(function (v) { if (v !== m && Math.abs((v.currentTime || 0) - t) > 0.08) { try { v.currentTime = t; } catch (e) {} } playSafe(v); });
    this.btn.innerHTML = ICON_PAUSE;
    this.btn.setAttribute("aria-label", "Pause all");
    window.cancelAnimationFrame(this.raf);
    this.raf = window.requestAnimationFrame(this.tick);
  };
  SyncPlayer.prototype.pause = function () {
    this.playing = false;
    window.cancelAnimationFrame(this.raf);
    this.videos.forEach(function (v) { v.pause(); });
    this.btn.innerHTML = ICON_PLAY;
    this.btn.setAttribute("aria-label", "Play all");
    var self = this;
    window.setTimeout(function () { self.sync(); self.ui(); }, 60);
  };
  SyncPlayer.prototype.seek = function (t) {
    this.videos.forEach(function (v) { try { v.currentTime = t; } catch (e) {} });
    this.ui();
  };
  SyncPlayer.prototype.setRate = function (r) { this.rate = r; this.videos.forEach(function (v) { v.playbackRate = r; }); };
  SyncPlayer.prototype.destroy = function () {
    this.pause();
    this.videos.forEach(function (v) { try { v.removeAttribute("src"); v.load(); } catch (e) {} });
    this.videos = [];
  };
  /* lazy: keep the source in data-src (poster only) until the player is started; used on phones and with data saver. */
  function makeVideo(src, poster, label, lazy) {
    var v = el("video", { muted: true, loop: true, playsinline: true, preload: lazy ? "none" : "auto", poster: poster, "aria-label": label });
    v.muted = true;
    if (lazy) v.setAttribute("data-src", src); else v.src = src;
    return v;
  }
  function hydrate(v) {
    var d = v.getAttribute("data-src");
    if (d && !v.getAttribute("src")) { v.preload = "auto"; v.src = d; }
  }
  /* Start now when autoplay is fine; otherwise show the posters with one big play button over the stage. */
  function startOrOffer(stage, player) {
    if (autoplayOK()) { player.play(); return; }
    var b = el("button", { type: "button", class: "stage-play", "aria-label": "Play all videos", html: ICON_PLAY });
    b.addEventListener("click", function () { player.userPaused = false; player.play(); });
    player.onplay = function () { b.remove(); };
    stage.appendChild(b);
  }

  /* ---------------------------------------------------------------- novel views (aerial) block on the page */
  var VIEWS_4 = [["chase", "Aerial chase camera (novel view)"], ["front", "Front camera (the scene's own)"], ["front_left", "Front-left camera (novel view)"], ["front_right", "Front-right camera (novel view)"]];
  function buildViews(holder, caseId, player, lazy, row) {
    var grid = el("div", { class: "views-grid" + (row ? " row4" : "") });
    var vids = [];
    VIEWS_4.forEach(function (vw, i) {
      var v = makeVideo("assets/video/aerial/" + caseId + "/" + vw[0] + ".mp4", "assets/img/posters/aerial/" + caseId + "_" + vw[0] + ".webp", vw[1] + ", " + caseId, lazy && i > 0);
      if (i > 0 && !lazy) v.preload = "metadata";
      if (i === 0 && lazy) v.preload = "metadata";
      grid.appendChild(el("figure", null, [v, el("figcaption", { text: vw[1] })]));
      vids.push(v);
    });
    holder.appendChild(grid);
    player.set(vids);
    return vids;
  }
  var aerial = { player: null, glb: null, caseId: null, visible: false, wasPlaying: false };
  function selectAerial(id) {
    var box = $("#aerial-player");
    if (!box) return;
    aerial.caseId = id;
    $$("#aerial-chips .chip").forEach(function (c) { var on = c.getAttribute("data-case") === id; c.classList.toggle("active", on); c.setAttribute("aria-pressed", on ? "true" : "false"); });
    if (aerial.player) aerial.player.destroy();
    if (aerial.glb) { aerial.glb.destroy(); aerial.glb = null; }
    box.innerHTML = "";
    var sc = sceneById(id);
    var wrap = el("div", { class: "views-panel" + (sc && sc.glb ? " both" : "") });
    if (sc && sc.glb) {
      var gbox = el("div", { class: "glb-box" });
      wrap.appendChild(el("div", { class: "glb-col" }, [gbox]));
      if (window.DMGlb) aerial.glb = window.DMGlb.mount(gbox, sc.glb, { label: "Interactive 3D model of " + sc.title,
        clock: function () { var p = aerial.player, v = p && p.videos[0]; return v ? v.currentTime : 0; } });
    }
    var stage = el("div", { class: "player-stage" });
    aerial.player = new SyncPlayer({ label: "Playback for the four views", stage: stage, hint: "All four views share one clock." });
    stage.appendChild(aerial.player.bar);
    var auto = autoplayOK();
    buildViews(stage, id, aerial.player, !auto, !(sc && sc.glb));
    wrap.appendChild(stage);
    box.appendChild(wrap);
    if (!auto) startOrOffer(stage, aerial.player);
    var foot = el("div", { class: "views-foot" }, [el("span", { text: (sc ? sc.title + " · " : "") + taskLabel(sc ? sc.task : "") + " · " + id + " · GPT-6 Astra" })]);
    if (sc) foot.appendChild(el("button", { type: "button", text: "Open this scene with all agents ↗", onclick: function () { openScene(id, { tab: "grid", compact: false }); } }));
    box.appendChild(foot);
    if (aerial.visible && auto && !aerial.player.userPaused) aerial.player.play();
  }
  if ($("#aerial-chips") && S.aerial && S.aerial.length) {
    S.aerial.forEach(function (a) {
      var c = el("button", { type: "button", class: "chip", "data-case": a.case_id, "aria-pressed": "false", html: esc(a.title) + "<small>" + taskLabel(a.task) + " &middot; " + esc(a.case_id) + "</small>" });
      c.addEventListener("click", function () { selectAerial(a.case_id); });
      $("#aerial-chips").appendChild(c);
    });
    selectAerial(S.aerial[0].case_id);
    if (hasIO) new IntersectionObserver(function (en) {
      aerial.visible = en[0].isIntersecting;
      if (!aerial.player) return;
      if (aerial.visible) { if (autoplayOK() && !aerial.player.userPaused && !(dlg && dlg.open)) aerial.player.play(); }
      else aerial.player.pause();
    }, { threshold: 0.25 }).observe($("#aerial-player"));
  }

  /* ---------------------------------------------------------------- scene dialog */
  var dState = { id: null, agent: null, tab: "grid", players: [], prevHash: "", resumeAerial: false, compact: false, metric: "rubric" };
  /* compact: opened from the hero tiles, which show only inputs, renders and novel views. */
  function hasViews(s) { return !!s.views || (S.aerial || []).some(function (a) { return a.case_id === s.case_id; }); }
  function dialogTabs(s) {
    var tabs = [["inputs", "Task inputs"], ["grid", "Agent renders"]];
    if (hasViews(s) || s.glb) tabs.push(["views", s.glb ? "Novel views & 3D" : "Novel views"]);
    return tabs;
  }
  function killPlayers() {
    dState.players.forEach(function (p) { p.destroy(); }); dState.players = [];
    if (glbView) { glbView.destroy(); glbView = null; }
  }
  function writeHash() {
    if (!dState.id) return;
    var h = "#scene=" + dState.id + (dState.agent ? "&agent=" + dState.agent : "") + (dState.tab && dState.tab !== "grid" ? "&tab=" + dState.tab : "") + (dState.compact ? "&view=compact" : "");
    try { history.replaceState(null, "", h); } catch (e) {}
  }
  function openScene(id, opts) {
    var s = sceneById(id);
    if (!s || !dlg) return;
    opts = opts || {};
    pauseAllPreviews();
    var intro = $("#intro-player"); if (intro) intro.pause();
    if (!dlg.open) {
      dState.prevHash = /^#scene=/.test(location.hash) ? "" : location.hash;
      dState.resumeAerial = !!(aerial.player && aerial.player.playing);
      if (aerial.player) aerial.player.pause();
    }
    dState.id = id;
    if (opts.compact !== undefined) dState.compact = !!opts.compact;
    dState.agent = opts.agent && s.agents.indexOf(opts.agent) >= 0 ? opts.agent : agentsByScore(s)[0];
    var tabs = dialogTabs(s).map(function (t) { return t[0]; });
    dState.tab = opts.tab && tabs.indexOf(opts.tab) >= 0 ? opts.tab : "grid";
    renderSceneDialog();
    if (!dlg.open) {
      if (dlg.showModal) dlg.showModal(); else dlg.setAttribute("open", "");
      document.body.classList.add("dialog-open");
    }
    dlg.scrollTop = 0;
    writeHash();
  }
  function renderSceneDialog() {
    var s = sceneById(dState.id);
    killPlayers();
    $("#dlg-cat").textContent = s.dataset + " · " + taskLabel(s.task);
    $("#dlg-eyebrow").textContent = s.case_id;
    $("#dlg-title").textContent = s.title;
    $("#dlg-desc").textContent = s.task === "v2c"
      ? "The agents saw this 8 s recorded clip and its calibration, and had to rebuild it as a program."
      : "The agents saw only the first frame, a description and the future ego trajectory; the recorded clip is shown for illustration.";
    var sel = $("#dlg-agent");
    sel.innerHTML = "";
    agentsByScore(s).forEach(function (a) {
      sel.appendChild(el("option", { value: a, text: name(a) }));
    });
    sel.value = dState.agent;
    var tabsBox = $("#dlg-tabs");
    tabsBox.innerHTML = "";
    var tabs = dialogTabs(s);
    tabs.forEach(function (t) {
      var on = t[0] === dState.tab;
      var b = el("button", { type: "button", role: "tab", id: "dlg-tab-" + t[0], "aria-controls": "dlg-panel", "aria-selected": on ? "true" : "false", tabindex: on ? "0" : "-1", text: t[1] });
      b.addEventListener("click", function () { switchTab(t[0]); });
      tabsBox.appendChild(b);
    });
    renderPanel();
  }
  function switchTab(tab, focus) {
    dState.tab = tab;
    $$("#dlg-tabs [role=tab]").forEach(function (b) {
      var on = b.id === "dlg-tab-" + tab;
      b.setAttribute("aria-selected", on ? "true" : "false");
      b.tabIndex = on ? 0 : -1;
      if (on && focus) b.focus();
      if (on && b.scrollIntoView) b.scrollIntoView({ inline: "nearest", block: "nearest" });
    });
    renderPanel();
    writeHash();
  }
  $("#dlg-tabs") && $("#dlg-tabs").addEventListener("keydown", function (e) {
    var tabs = $$("#dlg-tabs [role=tab]");
    var i = tabs.indexOf(document.activeElement);
    if (i < 0) return;
    var j = e.key === "ArrowRight" ? i + 1 : e.key === "ArrowLeft" ? i - 1 : e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 : null;
    if (j === null) return;
    e.preventDefault();
    switchTab(tabs[(j + tabs.length) % tabs.length].id.replace("dlg-tab-", ""), true);
  });
  function renderPanel() {
    var s = sceneById(dState.id);
    killPlayers();
    var box = $("#dlg-panels");
    box.innerHTML = "";
    var panel = el("div", { role: "tabpanel", id: "dlg-panel", "aria-labelledby": "dlg-tab-" + dState.tab, tabindex: "0" });
    box.appendChild(panel);
    if (dState.tab === "grid") panelGrid(panel, s);
    else if (dState.tab === "inputs") panelInputs(panel, s);
    else if (dState.tab === "rubrics") panelRubrics(panel, s);
    else if (dState.tab === "bev") panelBev(panel, s);
    else panelViews(panel, s);
  }
  var gridRefs = null;
  function selectAgent(a) {
    var s = sceneById(dState.id);
    if (!s || s.agents.indexOf(a) < 0) return;
    dState.agent = a;
    $("#dlg-agent").value = a;
    writeHash();
    if (dState.tab === "grid" && gridRefs) gridRefs.update();
  }
  $("#dlg-agent") && $("#dlg-agent").addEventListener("change", function () {
    selectAgent(this.value);
    if (dState.tab === "bev" || dState.tab === "rubrics") renderPanel();
  });

  /* Per-clip metrics shown beside the renders (values from scenes.js; FID / FVD are pooled, so not per clip). */
  function ratio(k) { return function (sc) { return sc[k] && sc[k][1] ? sc[k][0] / sc[k][1] : null; }; }
  function val(k) { return function (sc) { return typeof sc[k] === "number" ? sc[k] : null; }; }
  function clipMetrics(s) {
    var frac = function (k) { return function (v, sc) { return sc[k][0] + "/" + sc[k][1]; }; };
    var cnt = function (k, w) { return function (v, sc) { return sc[k][0] + "/" + sc[k][1] + " " + w; }; };
    var nm = function (w) { return function () { return w; }; };
    var p1 = function (v) { return (100 * v).toFixed(1) + "%"; };
    var m = [
      { key: "rubric", sub: cnt("rubric", "rubrics"), label: "Fidelity · rubrics passed", get: ratio("rubric"), max: 1, fmt: frac("rubric"), short: p1, big: p1, note: "A rubric passes only if every one of its time-windowed checkpoints passes." },
      { key: "cp", sub: cnt("cp", "checkpoints"), label: "Fidelity · checkpoints passed", get: ratio("cp"), max: 1, fmt: frac("cp"), short: p1, big: p1, note: "Single front-view checks judged on the agent's render." },
      { key: "plaus", sub: cnt("plaus", "questions"), label: "Plausibility · questions passed", get: ratio("plaus"), max: 1, fmt: frac("plaus"), short: p1, big: p1, note: "Collision, road-topology and motion questions judged on the bird's-eye view; unassessable counts as failed." },
      { key: "cd", sub: nm("Chamfer distance"), label: "Geometry · Chamfer distance (m)", get: val("cd"), lower: true, fmt: function (v) { return v.toFixed(2); }, short: function (v) { return "CD " + v.toFixed(2) + " m"; }, big: function (v) { return v.toFixed(2) + " m"; }, note: "Lower is better. Virtual LiDAR scan of the built scene against the recorded LiDAR." },
      { key: "absrel", sub: nm("AbsRel"), label: "Geometry · AbsRel depth error", get: val("absrel"), lower: true, fmt: function (v) { return (100 * v).toFixed(1) + "%"; }, short: function (v) { return "AbsRel " + (100 * v).toFixed(1) + "%"; }, big: function (v) { return (100 * v).toFixed(1) + "%"; }, note: "Lower is better. Absolute relative depth error over pixels where both depth maps are valid." },
      { key: "delta1", sub: nm("δ₁ accuracy"), label: "Geometry · δ₁ depth accuracy", get: val("delta1"), max: 1, fmt: p1, short: function (v) { return "δ₁ " + p1(v); }, big: p1, note: "Higher is better. Share of pixels whose depth ratio is below 1.25." }
    ];
    if (s.task === "v2c") m.push(
      { key: "ade", sub: nm("ego ADE"), label: "Ego trajectory · ADE (m)", get: val("ade"), lower: true, fmt: function (v) { return v.toFixed(2); }, short: function (v) { return "ADE " + v.toFixed(2) + " m"; }, big: function (v) { return v.toFixed(2) + " m"; }, note: "Lower is better. Mean ego position error against the recorded trajectory over the 8 s clip." },
      { key: "fde", sub: nm("ego FDE"), label: "Ego trajectory · FDE (m)", get: val("fde"), lower: true, fmt: function (v) { return v.toFixed(2); }, short: function (v) { return "FDE " + v.toFixed(2) + " m"; }, big: function (v) { return v.toFixed(2) + " m"; }, note: "Lower is better. Ego position error at the end of the clip." });
    return m.filter(function (x) { return s.agents.some(function (a) { return x.get(s.score[a] || {}) !== null; }); });
  }

  function panelGrid(panel, s) {
    var layout = el("div", { class: "detail-layout" });
    var left = el("div");
    var stage = el("div", { class: "player-stage" });
    var player = new SyncPlayer({ label: "Playback for the recorded clip and all agents", stage: stage, hint: "Select a tile to compare it with the recording." });
    dState.players.push(player);
    stage.appendChild(player.bar);
    var grid = el("div", { class: "vgrid" });
    var vids = [];
    var refLabel = s.task === "v2c" ? "Recorded clip (input)" : "Recorded clip (hidden from agent)";
    var refTile = el("figure", { class: "vtile ref" });
    var rv = makeVideo("assets/video/scenes/" + s.case_id + "/reference.mp4", "assets/img/posters/" + s.case_id + "/reference.webp", refLabel + " for " + s.case_id);
    refTile.appendChild(rv);
    refTile.appendChild(el("span", { class: "lbl", html: "<b>" + refLabel + "</b>" }));
    grid.appendChild(refTile);
    vids.push(rv);
    var tiles = {};
    var lazy = !autoplayOK();     /* phones / data saver: only the recording and the selected agent load before Play */
    agentsByScore(s).forEach(function (a) {
      var sc = s.score[a];
      var tile = el("button", { type: "button", class: "vtile", "data-agent": a, "aria-label": name(a) + (sc ? ", " + pct(sc.rubric[0], sc.rubric[1]) + "% of fidelity rubrics passed" : "") + ". Compare with the recording." });
      var v = makeVideo("assets/video/scenes/" + s.case_id + "/" + a + ".mp4", "assets/img/posters/" + s.case_id + "/" + a + ".webp", "Render by " + name(a), lazy && a !== dState.agent);
      tile.appendChild(v);
      tile.appendChild(el("span", { class: "lbl", html: "<b>" + esc(name(a)) + "</b><em></em>" }));
      tile.addEventListener("click", function () { selectAgent(a); });
      tiles[a] = tile;
      grid.appendChild(tile);
      vids.push(v);
    });
    stage.appendChild(grid);
    left.appendChild(stage);
    layout.appendChild(left);

    var mets = clipMetrics(s);
    if (!mets.some(function (m) { return m.key === dState.metric; })) dState.metric = "rubric";
    var side = el("aside", { class: "score-panel", "aria-label": "Scores on this clip" });
    side.appendChild(el("p", { class: "eyebrow", text: "Scores on this clip" }));
    var metSel = el("select", { class: "metric-select", "aria-label": "Metric" });
    mets.forEach(function (m) { metSel.appendChild(el("option", { value: m.key, text: m.label })); });
    metSel.value = dState.metric;
    side.appendChild(metSel);
    var big = el("div", { class: "score-big" });
    side.appendChild(big);
    var rowsBox = el("div", { class: "agent-rows" });
    var rowEls = {};
    agentsByScore(s).forEach(function (a) {
      var r = el("button", { type: "button", class: "agent-row", "data-agent": a, html: "<span class='nm'><img src='" + logo(a) + "' alt=''>" + esc(name(a)) + "</span><span class='trk' aria-hidden='true'><i></i></span><span class='v'></span>" });
      r.addEventListener("click", function () { selectAgent(a); });
      rowEls[a] = r;
      rowsBox.appendChild(r);
    });
    side.appendChild(rowsBox);
    var metNote = el("p", { class: "micro", style: "margin:12px 0 0" });
    side.appendChild(metNote);
    layout.appendChild(side);
    panel.appendChild(layout);
    function metricOf() { return mets.filter(function (m) { return m.key === dState.metric; })[0]; }
    function drawMetric(animate) {
      var m = metricOf();
      var vals = {};
      Object.keys(rowEls).forEach(function (a) { vals[a] = m.get(s.score[a] || {}); });
      var order = Object.keys(rowEls).sort(function (x, y) {
        var vx = vals[x], vy = vals[y];
        if (vx === null) return 1; if (vy === null) return -1;
        return m.lower ? vx - vy : vy - vx;
      });
      var max = m.max || Math.max.apply(null, order.map(function (a) { return vals[a] || 0; }).concat([1e-9]));
      var before = {};
      if (animate && !reduced()) order.forEach(function (a) { before[a] = rowEls[a].getBoundingClientRect().top; });
      order.forEach(function (a, i) {
        var r = rowEls[a], v = vals[a];
        r.classList.toggle("first", i === 0 && v !== null);
        $("i", r).style.setProperty("--value", v === null ? "0%" : (100 * Math.min(v, max) / max).toFixed(1) + "%");
        $(".v", r).textContent = v === null ? "n/a" : m.fmt(v, s.score[a] || {});
        rowsBox.appendChild(r);
        var em = $("em", tiles[a]);
        if (em) em.textContent = v === null ? "" : m.short(v, s.score[a] || {});
      });
      if (animate && !reduced()) order.forEach(function (a) {
        var dy = before[a] - rowEls[a].getBoundingClientRect().top;
        if (dy && rowEls[a].animate) rowEls[a].animate([{ transform: "translateY(" + dy + "px)" }, { transform: "none" }], { duration: 420, easing: "cubic-bezier(.2,.7,.2,1)" });
      });
      metNote.textContent = m.note;
      gridRefs && gridRefs.big();
    }
    metSel.addEventListener("change", function () { dState.metric = metSel.value; drawMetric(true); });

    var row = el("div", { class: "compare-row" });
    var cmpCol = el("div"), bevCol = el("div");
    cmpCol.appendChild(el("div", { class: "compare-head" }, [el("h4", { text: "Wipe comparison" }), el("span", { text: "Drag across the frame" })]));
    var bevTitle = el("span");
    bevCol.appendChild(el("div", { class: "compare-head" }, [el("h4", { text: "Bird's-eye view at t = 0" }), bevTitle]));
    var bevBox = el("div", { class: "bev-box" });
    bevCol.appendChild(bevBox);
    row.appendChild(cmpCol); row.appendChild(bevCol);
    var cmp = el("div", { class: "compare" });
    var bottom = makeVideo("assets/video/scenes/" + s.case_id + "/reference.mp4", "assets/img/posters/" + s.case_id + "/reference.webp", "Recorded clip", lazy);
    var topV = null;
    var handle = el("div", { class: "handle" });
    var range = el("input", { type: "range", min: "0", max: "100", value: "50", "aria-label": "Wipe position between the recording and the render" });
    var tagR = el("span", { class: "tag-r" });
    range.addEventListener("input", function () { if (topV) topV.style.clipPath = "inset(0 0 0 " + range.value + "%)"; handle.style.left = range.value + "%"; });
    cmp.appendChild(bottom);
    cmp.appendChild(handle);
    cmp.appendChild(el("span", { class: "tag-l", text: "Recorded" }));
    cmp.appendChild(tagR);
    cmp.appendChild(range);
    cmpCol.appendChild(cmp);
    panel.appendChild(row);
    function drawBev(a) {
      bevBox.innerHTML = "";
      bevTitle.textContent = name(a);
      var img = el("img", { src: "assets/img/bev/" + s.case_id + "/" + a + ".webp", alt: "Bird's-eye view of the scene built by " + name(a) + ", with 0 to 8 s trajectories", loading: "lazy" });
      img.addEventListener("error", function () { bevBox.innerHTML = "<span class='bev-none'>No bird's-eye view for this agent.</span>"; });
      zoomable(img, name(a) + " · " + s.case_id + " · first-frame bird's-eye view with 0–8 s trajectories");
      bevBox.appendChild(img);
    }
    player.set(vids.concat([bottom]));

    gridRefs = {
      big: function () {
        var a = dState.agent, sc = s.score[a] || {}, m = metricOf();
        var v = m.get(sc);
        var rank = Object.keys(rowEls).filter(function (k) { var w = m.get(s.score[k] || {}); return w !== null && v !== null && (m.lower ? w < v : w > v); }).length + 1;
        big.innerHTML = "<div><b>" + (v === null ? "n/a" : m.big(v, sc)) + "</b><span>" + esc(name(a)) + (v === null ? "" : " &middot; " + esc(m.sub(v, sc))) + "</span></div>" +
          "<div><b>" + (v === null ? "&ndash;" : "#" + rank) + "</b><span>of " + Object.keys(rowEls).length + " shown agents</span></div>";
      },
      update: function () {
        var a = dState.agent;
        Object.keys(tiles).forEach(function (k) { tiles[k].classList.toggle("sel", k === a); });
        $$(".agent-row", rowsBox).forEach(function (r) { r.classList.toggle("active", r.getAttribute("data-agent") === a); r.setAttribute("aria-pressed", r.getAttribute("data-agent") === a ? "true" : "false"); });
        gridRefs.big();
        if (topV) { player.remove(topV); try { topV.removeAttribute("src"); topV.load(); } catch (e) {} topV.remove(); }
        topV = makeVideo("assets/video/scenes/" + s.case_id + "/" + a + ".mp4", "assets/img/posters/" + s.case_id + "/" + a + ".webp", "Render by " + name(a), lazy && !player.playing);
        hydrate($("video", tiles[a]));
        topV.classList.add("top");
        topV.style.clipPath = "inset(0 0 0 " + range.value + "%)";
        cmp.insertBefore(topV, handle);
        player.add(topV);
        tagR.textContent = name(a);
        drawBev(a);
      }
    };
    gridRefs.update();
    drawMetric(false);
    startOrOffer(stage, player);
  }

  function trajectorySvg(pts) {
    var W = 240, H = 240, pad = 28;
    var xs = pts.map(function (p) { return -p[1]; }), ys = pts.map(function (p) { return p[0]; });
    var minX = Math.min.apply(null, xs), maxX = Math.max.apply(null, xs), minY = Math.min.apply(null, ys), maxY = Math.max.apply(null, ys);
    var span = Math.max(maxX - minX, maxY - minY, 10);
    var cx = (minX + maxX) / 2, cy = (minY + maxY) / 2, sc = (W - 2 * pad) / span;
    function X(v) { return W / 2 + (v - cx) * sc; }
    function Y(v) { return H / 2 - (v - cy) * sc; }
    var d = pts.map(function (p, i) { return (i ? "L" : "M") + X(-p[1]).toFixed(1) + "," + Y(p[0]).toFixed(1); }).join(" ");
    var dots = pts.map(function (p, i) {
      var big = i % 4 === 0;
      return "<circle cx='" + X(-p[1]).toFixed(1) + "' cy='" + Y(p[0]).toFixed(1) + "' r='" + (big ? 4 : 2.5) + "' fill='var(--rust)' stroke='var(--card)' stroke-width='1.5'/>" +
        (big ? "<text x='" + (X(-p[1]) + 7).toFixed(1) + "' y='" + (Y(p[0]) + 4).toFixed(1) + "' font-size='11' fill='var(--muted)'>" + (i / 2) + " s</text>" : "");
    }).join("");
    var scaleLen = span > 40 ? 20 : 10;
    return "<svg viewBox='0 0 " + W + " " + H + "' role='img' aria-label='Future ego trajectory, 17 poses at 2 Hz, forward is up'>" +
      "<rect x='0' y='0' width='" + W + "' height='" + H + "' rx='8' fill='var(--surface)'/>" +
      "<path d='" + d + "' fill='none' stroke='var(--rust)' stroke-width='2.5' stroke-linecap='round'/>" + dots +
      "<line x1='12' y1='" + (H - 12) + "' x2='" + (12 + scaleLen * sc).toFixed(1) + "' y2='" + (H - 12) + "' stroke='var(--muted)' stroke-width='2'/>" +
      "<text x='12' y='" + (H - 17) + "' font-size='10' fill='var(--muted)'>" + scaleLen + " m</text>" +
      "<text x='" + (W - 10) + "' y='16' font-size='10' text-anchor='end' fill='var(--muted)'>forward &#8593;</text></svg>";
  }
  function panelInputsV2C(panel, s) {
    var g = el("div", { class: "inputs-grid" });
    var left = el("div", { class: "detail-card" });
    left.appendChild(el("p", { class: "eyebrow", text: "Input 1 · Recorded clip (8 s)" }));
    var stage = el("div", { class: "player-stage" });
    var player = new SyncPlayer({ label: "Playback for the recorded clip", stage: stage, hint: "" });
    dState.players.push(player);
    stage.appendChild(player.bar);
    var v = makeVideo("assets/video/scenes/" + s.case_id + "/reference.mp4", "assets/img/posters/" + s.case_id + "/reference.webp", "Recorded clip for " + s.case_id, !autoplayOK());
    stage.appendChild(el("figure", { class: "vtile ref" }, [v]));
    left.appendChild(stage);
    player.set([v]);
    var right = el("div", { class: "detail-card" });
    right.appendChild(el("p", { class: "eyebrow", text: "Input 2 · Camera calibration" }));
    right.appendChild(el("p", { text: "Front-camera intrinsics and the camera's pose on the ego vehicle, so the program can render from the same viewpoint and frame grid as the recording." }));
    right.appendChild(el("p", { class: "eyebrow", style: "margin-top:22px", text: "Task" }));
    right.appendChild(el("p", { text: "Write a Blender program that rebuilds this driving scene and renders the same 8 s front-camera view." }));
    g.appendChild(left);
    g.appendChild(right);
    panel.appendChild(g);
    startOrOffer(stage, player);
  }
  function panelInputs(panel, s) {
    if (s.task === "v2c") { panelInputsV2C(panel, s); return; }
    var g = el("div", { class: "inputs-grid" });
    var left = el("div", { class: "detail-card" });
    left.appendChild(el("p", { class: "eyebrow", text: "Input 1 · First frame" }));
    var img = el("img", { src: "assets/img/inputs/" + s.case_id + "_first_frame.webp", alt: "First frame given to the agent for " + s.case_id, loading: "lazy" });
    zoomable(img, "First frame given to the agents for " + s.case_id + ".");
    left.appendChild(img);
    if (s.trajectory) {
      left.appendChild(el("p", { class: "eyebrow", style: "margin-top:22px", text: "Input 3 · Future ego trajectory" }));
      left.appendChild(el("div", { class: "traj", html: trajectorySvg(s.trajectory) }));
      left.appendChild(el("p", { class: "micro", style: "margin:8px 0 0", text: "17 poses at 2 Hz in the first-frame ego frame." }));
    }
    var right = el("div", { class: "detail-card" });
    right.appendChild(el("p", { class: "eyebrow", text: "Input 2 · Description" }));
    var full = s.description || "";
    var paras = full.split(/\n\s*\n/);
    var excerpt = paras.slice(0, 2).join("\n\n");
    var words = full.split(/\s+/).length;
    var desc = el("div", { class: "desc", tabindex: "0", text: excerpt });
    right.appendChild(desc);
    if (paras.length > 2) {
      var more = el("button", { type: "button", class: "link-btn", "aria-expanded": "false", text: "Show the full description (" + words + " words)" });
      more.addEventListener("click", function () {
        var open = more.getAttribute("aria-expanded") === "true";
        desc.textContent = open ? excerpt : full;
        more.setAttribute("aria-expanded", open ? "false" : "true");
        more.textContent = open ? "Show the full description (" + words + " words)" : "Show the excerpt only";
      });
      right.appendChild(more);
    }
    g.appendChild(left);
    g.appendChild(right);
    panel.appendChild(g);
  }

  var GROUP_CAT = { B: "Basic", S: "Static", D: "Dynamic" };
  function taskRank(task) { return (MAIN && MAIN[task] ? MAIN[task].rows : []).map(function (r) { return r.agent; }); }
  function vIcon(code, label) {
    var sym = code === "p" ? "&#10003;" : code === "f" ? "&times;" : "?";
    var word = code === "p" ? "pass" : code === "f" ? "fail" : "unassessable (counted as fail)";
    return { html: sym, cls: "vi " + code, word: word, label: label + ": " + word };
  }
  function timeText(t) {
    if (!t || t[0] === null || t[0] === undefined) return "";
    var a = Number(t[0]), b = Number(t[1]);
    return a === b ? a.toFixed(1) + " s" : a.toFixed(1) + "–" + b.toFixed(1) + " s";
  }
  var rubricSet = "show";
  function panelRubrics(panel, s) {
    var d = R[s.case_id];
    var open = {};
    var controls = el("div", { class: "controls" });
    controls.appendChild(el("div", null, [el("span", { class: "ctl-label", text: "Agents" }), makeSeg([["show", "Showcase " + s.agents.length], ["all", "All 15"]], rubricSet, function (v) { rubricSet = v; draw(); }, "Agent set", true)]));
    panel.appendChild(controls);
    panel.appendChild(el("div", { class: "vlegend", html: "<span><span class='vi p' aria-hidden='true'>&#10003;</span> pass</span><span><span class='vi f' aria-hidden='true'>&times;</span> fail</span><span><span class='vi u' aria-hidden='true'>?</span> unassessable (counted as fail)</span><span>Select a rubric to expand its checkpoints; select a cell to read the verdicts.</span>" }));
    var wrap = el("div", { class: "table-scroll" });
    panel.appendChild(wrap);
    var notePanel = el("div", { class: "note-panel", "aria-live": "polite" });
    panel.appendChild(notePanel);
    var idx = 0, offs = [];
    d.rubrics.forEach(function (rb) { offs.push(idx); idx += rb.cps.length; });
    function cpCode(a, ri, ci) { return d.verdicts[a].charAt(offs[ri] + ci) || "u"; }
    function rubCode(a, ri) {
      var codes = d.rubrics[ri].cps.map(function (_, ci) { return cpCode(a, ri, ci); });
      if (codes.every(function (c) { return c === "p"; })) return "p";
      if (codes.indexOf("f") >= 0) return "f";
      return "u";
    }
    function showNote(a, ri, onlyCi) {
      var rb = d.rubrics[ri];
      var html = "<h4>" + esc(name(a)) + " &middot; " + esc(rb.id) + " " + esc(rb.title) + "</h4><ul>";
      rb.cps.forEach(function (cp, ci) {
        if (onlyCi !== undefined && ci !== onlyCi) return;
        var code = cpCode(a, ri, ci);
        var n = (d.notes[a] || {})[cp.id];
        html += "<li><span class='vchip " + code + "'>" + vIcon(code, "").word + "</span><span class='mono micro'>" + esc(cp.id) + (timeText(cp.t) ? " &middot; " + timeText(cp.t) : "") + "</span><div>" + esc(cp.text) + "</div>" +
          (n ? "<div class='micro'><b>Judge note:</b> " + esc(n) + "</div>" : "") + "</li>";
      });
      notePanel.innerHTML = html + "</ul>";
    }
    function draw() {
      var agents = taskRank(s.task).filter(function (a) { return d.verdicts[a] && (rubricSet === "all" || s.agents.indexOf(a) >= 0); });
      var t = el("table", { class: "data rubric-table" });
      t.appendChild(el("caption", { class: "sr-only", text: taskLabel(s.task) + " fidelity rubric verdicts for " + s.case_id }));
      var hr = el("tr", null, [el("th", { scope: "col", text: "Rubric (" + d.rubrics.length + ")" })]);
      agents.forEach(function (a) { hr.appendChild(el("th", { scope: "col", class: "agent", text: name(a) })); });
      t.appendChild(el("thead", null, [hr]));
      var tb = el("tbody");
      d.rubrics.forEach(function (rb, ri) {
        var cat = GROUP_CAT[rb.group.charAt(0)] || "";
        var isOpen = !!open[rb.id];
        var tr = el("tr");
        var btn = el("button", { type: "button", "aria-expanded": isOpen ? "true" : "false", html: "<span class='meta mono'>" + esc(rb.id) + " &middot; " + esc(rb.group) + " &middot; " + cat + " &middot; " + rb.cps.length + " CP</span>" + esc(rb.title) });
        btn.addEventListener("click", function () { open[rb.id] = !isOpen; draw(); });
        tr.appendChild(el("td", { class: "rub" }, [btn]));
        agents.forEach(function (a) {
          var ic = vIcon(rubCode(a, ri), name(a) + ", " + rb.title);
          var b = el("button", { type: "button", class: ic.cls, html: ic.html, "aria-label": ic.label });
          b.addEventListener("click", function () { showNote(a, ri); });
          tr.appendChild(el("td", { class: "v" }, [b]));
        });
        tb.appendChild(tr);
        if (isOpen) rb.cps.forEach(function (cp, ci) {
          var row = el("tr", { class: "cp" });
          row.appendChild(el("td", { class: "rub", html: "<span class='meta mono'>" + esc(cp.id) + (timeText(cp.t) ? " &middot; " + timeText(cp.t) : "") + "</span>" + esc(cp.text) }));
          agents.forEach(function (a) {
            var ic = vIcon(cpCode(a, ri, ci), name(a) + ", " + cp.id);
            var b = el("button", { type: "button", class: ic.cls, html: ic.html, "aria-label": ic.label });
            b.addEventListener("click", function () { showNote(a, ri, ci); });
            row.appendChild(el("td", { class: "v" }, [b]));
          });
          tb.appendChild(row);
        });
      });
      t.appendChild(tb);
      var fr = el("tr", null, [el("td", { text: "Rubrics passed on this clip" })]);
      agents.forEach(function (a) {
        var n = d.rubrics.filter(function (_, ri) { return rubCode(a, ri) === "p"; }).length;
        fr.appendChild(el("td", { html: n + "/" + d.rubrics.length + "<br><span class='micro'>" + pct(n, d.rubrics.length) + "%</span>" }));
      });
      t.appendChild(el("tfoot", null, [fr]));
      wrap.innerHTML = "";
      wrap.appendChild(t);
    }
    draw();
  }

  var QCAT = { collision: "Collision", topology: "Topology", motion: "Motion" };
  function panelBev(panel, s) {
    var d = B[s.case_id];
    var agents = taskRank(d.task).filter(function (a) { return d.agents[a]; });
    var cur = d.agents[dState.agent] ? dState.agent : agents[0];
    panel.appendChild(el("p", { class: "micro", html: "The judge sees one first-frame bird's-eye view of the built scene: a top-down Cycles render of the agent's own geometry at t = 0, with participant boxes and their 0&ndash;8 s trajectories. <b>E</b> is the ego reference box (red), <b>V#</b> vehicles, <b>B#</b> two-wheelers, <b>P#</b> pedestrians, <b>S#</b> signal heads. Dots mark every second and tags every 2 s; the grid is 10 m. Only the scene-specific subset of the 15 fixed questions applies; unassessable counts as failed. Map header and legend were cropped and replaced by this English legend." }));
    var picks = el("div", { class: "agent-picks", role: "group", "aria-label": "Agent" });
    panel.appendChild(picks);
    var layout = el("div", { class: "bev-layout" });
    var imgBox = el("div", { class: "bev-img" });
    var qBox = el("div", { class: "detail-card", style: "padding:6px 18px 12px" });
    layout.appendChild(imgBox); layout.appendChild(qBox);
    panel.appendChild(layout);
    var matrixWrap = el("div");
    panel.appendChild(matrixWrap);
    function passCount(a) { return (d.agents[a].verdicts.match(/p/g) || []).length; }
    function draw() {
      picks.innerHTML = "";
      agents.forEach(function (a) {
        var b = el("button", { type: "button", class: "agent-pick" + (a === cur ? " active" : ""), "aria-pressed": a === cur ? "true" : "false", html: "<img src='" + logo(a) + "' alt=''>" + esc(name(a)) + " <span>" + passCount(a) + "/" + d.questions.length + "</span>" });
        b.addEventListener("click", function () { cur = a; draw(); });
        picks.appendChild(b);
      });
      var src = "assets/img/bev/" + s.case_id + "/" + cur + ".webp";
      imgBox.innerHTML = "";
      var img = el("img", { src: src, alt: "First-frame bird's-eye view of the scene built by " + name(cur) + " for " + s.case_id + ", with 0 to 8 second trajectories", loading: "lazy" });
      zoomable(img, name(cur) + " · " + s.case_id + " · first-frame bird's-eye view");
      imgBox.appendChild(img);
      imgBox.appendChild(el("p", { class: "micro", style: "margin:6px 2px 0", text: name(cur) + " · " + s.case_id + " · select to enlarge" }));
      var ag = d.agents[cur];
      var html = "<h4 class='panel-title' style='margin-top:12px'>" + esc(name(cur)) + " &middot; " + passCount(cur) + " of " + d.questions.length + " plausibility rubrics passed</h4>";
      d.questions.forEach(function (q, i) {
        var code = ag.verdicts.charAt(i) || "u";
        var n = ag.notes[q.id];
        html += "<div class='bev-q'><div><span class='vchip " + code + "'>" + (code === "p" ? "&#10003; pass" : code === "f" ? "&times; fail" : "? unassessable") + "</span></div><div><div class='qid'>" + esc(q.id) + " &middot; " + (QCAT[q.category] || esc(q.category)) + "</div><div>" + esc(q.text) + "</div>" + (n ? "<div class='qn'><b>Judge note:</b> " + esc(n) + "</div>" : "") + "</div></div>";
      });
      if (!Object.keys(ag.notes).length) html += "<p class='micro' style='margin:10px 0 0'>Judge notes for this scene were not written in English and are omitted.</p>";
      qBox.innerHTML = html;
      var t = el("table", { class: "data rubric-table" });
      t.appendChild(el("caption", { class: "sr-only", text: "Plausibility verdicts per question and agent" }));
      var hr = el("tr", null, [el("th", { scope: "col", text: "Question" })]);
      agents.forEach(function (x) { hr.appendChild(el("th", { scope: "col", class: "agent", text: name(x) })); });
      t.appendChild(el("thead", null, [hr]));
      var tb = el("tbody");
      d.questions.forEach(function (q, i) {
        var tr = el("tr", null, [el("td", { class: "rub", html: "<span class='meta mono'>" + esc(q.id) + " &middot; " + (QCAT[q.category] || "") + "</span>" + esc(q.text) })]);
        agents.forEach(function (x) {
          var ic = vIcon(d.agents[x].verdicts.charAt(i) || "u", name(x) + ", " + q.id);
          var b = el("button", { type: "button", class: ic.cls, html: ic.html, "aria-label": ic.label });
          b.addEventListener("click", function () { cur = x; draw(); qBox.scrollIntoView({ behavior: smooth(), block: "nearest" }); });
          tr.appendChild(el("td", { class: "v" }, [b]));
        });
        tb.appendChild(tr);
      });
      t.appendChild(tb);
      var fr = el("tr", null, [el("td", { text: "Passed" })]);
      agents.forEach(function (x) { fr.appendChild(el("td", { text: passCount(x) + "/" + d.questions.length })); });
      t.appendChild(el("tfoot", null, [fr]));
      matrixWrap.innerHTML = "<h4 class='panel-title'>All showcase agents on this scene</h4>";
      var w = el("div", { class: "table-scroll" }); w.appendChild(t); matrixWrap.appendChild(w);
    }
    draw();
  }
  var glbView = null;
  function panelViews(panel, s) {
    var player = null;
    var wrap = el("div", { class: "views-panel" + (s.glb && hasViews(s) ? " both" : "") });
    if (s.glb) {
      var box = el("div", { class: "glb-box" });
      var col3d = el("div", { class: "glb-col" }, [box]);
      wrap.appendChild(col3d);
      /* the model follows the leader video; without videos it loops on its own over the 8 s clip */
      if (window.DMGlb) glbView = window.DMGlb.mount(box, s.glb, { label: "Interactive 3D model of " + s.title,
        clock: function () { var v = player && player.videos[0]; return v ? v.currentTime : (performance.now() / 1000) % 8; } });
      else box.appendChild(el("p", { class: "micro", text: "3D viewer unavailable." }));
    }
    if (hasViews(s)) {
      var stage = el("div", { class: "player-stage" });
      player = new SyncPlayer({ label: "Playback for the four views", stage: stage, hint: "GPT-6 Astra · display only, not scored." });
      dState.players.push(player);
      stage.appendChild(player.bar);
      buildViews(stage, s.case_id, player, !autoplayOK());
      wrap.appendChild(stage);
      startOrOffer(stage, player);
    }
    panel.appendChild(wrap);
  }
  function step(d) {
    var list = currentList().map(function (s) { return s.case_id; });
    if (list.indexOf(dState.id) < 0) list = scenes().map(function (s) { return s.case_id; });
    var i = list.indexOf(dState.id);
    var next = list[(i + d + list.length) % list.length];
    openScene(next, { tab: dState.tab });
  }
  if (dlg) {
    $("#dlg-prev").addEventListener("click", function () { step(-1); });
    $("#dlg-next").addEventListener("click", function () { step(1); });
    $("#dlg-close").addEventListener("click", function () { dlg.close(); });
    dlg.addEventListener("click", function (e) {
      if (e.target !== dlg) return;
      var r = dlg.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dlg.close();
    });
    dlg.addEventListener("close", function () {
      killPlayers();
      gridRefs = null;
      $("#dlg-panels").innerHTML = "";
      document.body.classList.remove("dialog-open");
      try { history.replaceState(null, "", dState.prevHash || location.pathname + location.search); } catch (e) {}
      dState.id = null;
      if (dState.resumeAerial && aerial.player && aerial.visible && autoplayOK()) aerial.player.play();
    });
  }
  function fromHash() {
    var h = location.hash;
    if (!dlg || !/^#scene=/.test(h)) return;
    var q = {};
    h.slice(1).split("&").forEach(function (kv) { var p = kv.split("="); q[decodeURIComponent(p[0])] = decodeURIComponent(p[1] || ""); });
    if (sceneById(q.scene) && (!dlg.open || dState.id !== q.scene)) openScene(q.scene, { agent: q.agent, tab: q.tab, compact: q.view === "compact" });
  }
  window.addEventListener("hashchange", fromHash);


  /* ---------------------------------------------------------------- 05 application videos */
  (function initApps() {
    var box = $("#apps-player"); if (!box) return;
    var v = $("#app-video"), cap = $("#app-caption"), tabs = $$(".app-tab", box), visible = false, cur = null, loops = 0, last = 0;
    function pick(btn, play) {
      if (cur === btn) return;
      cur = btn; loops = 0; last = 0;
      tabs.forEach(function (b) { b.setAttribute("aria-selected", b === btn ? "true" : "false"); b.tabIndex = b === btn ? 0 : -1; });
      v.pause();
      v.poster = btn.dataset.poster;
      v.src = btn.dataset.src;
      v.setAttribute("aria-label", btn.textContent);
      cap.textContent = btn.dataset.caption;
      if (play && visible && autoplayOK()) playSafe(v);
    }
    tabs.forEach(function (b, i) {
      b.addEventListener("click", function () { pick(b, true); });
      b.addEventListener("keydown", function (e) {
        var k = (e.key === "ArrowRight" || e.key === "ArrowDown") ? 1 : (e.key === "ArrowLeft" || e.key === "ArrowUp") ? -1 : 0;
        if (!k) return;
        e.preventDefault();
        var n = tabs[(i + k + tabs.length) % tabs.length]; n.focus(); pick(n, true);
      });
    });
    /* after a clip has looped twice, move on to the next one */
    v.addEventListener("timeupdate", function () {
      if (v.duration && v.currentTime < last - 1) {
        loops += 1;
        if (loops >= 2) { var i = tabs.indexOf(cur); pick(tabs[(i + 1) % tabs.length], true); return; }
      }
      last = v.currentTime;
    });
    v.addEventListener("click", function () { if (v.paused) playSafe(v); else v.pause(); });
    pick(tabs[0], false);
    if (hasIO) new IntersectionObserver(function (es) {
      visible = es[0].isIntersecting;
      if (visible && autoplayOK()) playSafe(v); else v.pause();
    }, { threshold: 0.35 }).observe(v);
  })();


  /* ---------------------------------------------------------------- 05 comparison with world models */
  (function initWorldModel() {
    var WM = window.DM_WORLDMODEL, det = $("#worldmodel");
    if (!det || !WM || !WM.cases || !WM.cases.length) { if (det) det.hidden = true; return; }
    var wm = { player: null, id: null, built: false };
    var MAIN_ROWS = [["recorded", "minimax_h3", "cosmos3_nano"], ["carla", "astra_front", "@first"]];
    var SIDE = ["astra_front_left", "astra_front", "astra_front_right"];
    function method(c, key) { return c.methods.filter(function (m) { return m.key === key; })[0]; }
    function tile(c, key, lazy, vids, label) {
      if (key === "@first") {
        return el("figure", { class: "wm-still" }, [el("img", { src: c.first_frame, alt: "Input first frame of " + c.title, loading: "lazy" }),
          el("figcaption", { text: "Input, 0 s" })]);
      }
      var m = method(c, key);
      if (!m) return null;
      var v = makeVideo(m.src, m.poster, (label || m.label) + ", " + c.case_id, lazy);
      vids.push(v);
      return el("figure", { class: m.kind === "built" ? "wm-built" : "", title: m.caption }, [v, el("figcaption", { text: label || m.label })]);
    }
    function select(id) {
      var c = WM.cases.filter(function (x) { return x.case_id === id; })[0];
      if (!c) return;
      wm.id = id;
      $$("#wm-chips .chip").forEach(function (b) { var on = b.getAttribute("data-case") === id; b.classList.toggle("active", on); b.setAttribute("aria-pressed", on ? "true" : "false"); });
      $("#wm-note").textContent = c.note || "";
      if (wm.player) wm.player.destroy();
      var box = $("#wm-player");
      box.innerHTML = "";
      var stage = el("div", { class: "player-stage" });
      wm.player = new SyncPlayer({ label: "Playback for the comparison", stage: stage, hint: "All clips share one clock." });
      stage.appendChild(wm.player.bar);
      var auto = autoplayOK(), vids = [];
      var grid = el("div", { class: "views-grid wm-grid" });
      MAIN_ROWS.forEach(function (row) { row.forEach(function (k) { var t = tile(c, k, !auto && vids.length > 0, vids); if (t) grid.appendChild(t); }); });
      stage.appendChild(grid);
      var sideVids = SIDE.filter(function (k) { return method(c, k); });
      if (sideVids.length) {
        stage.appendChild(el("p", { class: "wm-strip-h", text: "Only the built scene can be re-rendered from new cameras" }));
        var strip = el("div", { class: "views-grid wm-grid wm-strip" });
        SIDE.forEach(function (k) {
          var t = tile(c, k, !auto, vids, { astra_front_left: "Front-left", astra_front: "Front", astra_front_right: "Front-right" }[k]);
          if (t) strip.appendChild(t);
        });
        stage.appendChild(strip);
      }
      box.appendChild(stage);
      wm.player.set(vids);
      var pt = c.poster_time || 0;
      if (pt) wm.player.seek(pt);
      if (!auto) startOrOffer(stage, wm.player);
      else if (det.open) wm.player.play();
    }
    WM.cases.forEach(function (c) {
      var b = el("button", { type: "button", class: "chip", "data-case": c.case_id, "aria-pressed": "false", html: esc(c.title) + "<small>" + taskLabel(c.task) + " &middot; " + esc(c.case_id) + "</small>" });
      b.addEventListener("click", function () { select(c.case_id); });
      $("#wm-chips").appendChild(b);
    });
    det.addEventListener("toggle", function () {
      if (det.open) {
        if (!wm.built) { wm.built = true; select(WM.cases[0].case_id); }
        else if (wm.player && autoplayOK() && !wm.player.userPaused) wm.player.play();
      } else if (wm.player) wm.player.pause();
    });
  })();

  /* ---------------------------------------------------------------- start */
  heroRise();
  initReveal(document);
  fromHash();
})();
