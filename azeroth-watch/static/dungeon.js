/* Azeroth Watch — Dungeon run view.
 * Polls /api/dungeon every 2 s. All server text is written with textContent (never innerHTML).
 * No inline script (CSP script-src 'self'), no external libraries.
 */
(() => {
  "use strict";

  const POLL_MS = 2000;
  const TICK_MS = 1000;
  const STALL_SEC = 60;
  const SVG_NS = "http://www.w3.org/2000/svg";
  const MAP_NAMES = {
    0: "Eastern Kingdoms", 1: "Kalimdor", 34: "The Stockade", 36: "The Deadmines",
    389: "Ragefire Chasm", 530: "Outland", 571: "Northrend",
  };
  const ROLE_LABEL = { tank: "Tank", healer: "Healer", damage: "DPS" };
  const ROLE_COLOR = { tank: "#58a6ff", healer: "#3ad29f", damage: "#f2b84b" };

  const $ = (id) => document.getElementById(id);

  let data = null;      // last good payload
  let recvAt = 0;       // Date.now() when `data` arrived
  let feedKey = "";     // rebuild feed only when its content changes
  let errShown = false;

  // ---- helpers -----------------------------------------------------------

  function h(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function svgEl(tag, attrs) {
    const n = document.createElementNS(SVG_NS, tag);
    for (const k of Object.keys(attrs || {})) n.setAttribute(k, String(attrs[k]));
    return n;
  }

  function fmtDur(sec) {
    if (sec === null || sec === undefined || !Number.isFinite(sec)) return "—";
    const s = Math.max(0, Math.round(sec));
    const hh = Math.floor(s / 3600);
    const mm = Math.floor((s % 3600) / 60);
    const ss = s % 60;
    const pad = (v) => String(v).padStart(2, "0");
    return hh > 0 ? `${hh}:${pad(mm)}:${pad(ss)}` : `${mm}:${pad(ss)}`;
  }

  function fmtSecAgo(sec) {
    if (sec === null || sec === undefined || !Number.isFinite(sec)) return "—";
    return `${Math.max(0, Math.round(sec))} s`;
  }

  function fmtClock(epoch) {
    if (!epoch) return "—";
    return new Date(epoch * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function fmtXYZ(arr) {
    if (!Array.isArray(arr)) return "—";
    return arr.map((v) => Math.round(v)).join(", ");
  }

  function fmtNum(v, digits = 0) {
    return v === null || v === undefined || !Number.isFinite(v) ? "—" : Number(v).toFixed(digits);
  }

  // Seconds since the last poll; only live runs age between polls.
  function offsetSec() { return data ? (Date.now() - recvAt) / 1000 : 0; }
  function isLive() { return !!(data && data.run && data.run.live); }
  function adj(v) {
    if (v === null || v === undefined || !Number.isFinite(v)) return null;
    return isLive() ? v + offsetSec() : v;
  }

  // A member is "in the dungeon" only when on the run's map (coordinates from other maps are not comparable).
  function onDungeonMap(m) {
    const run = data && data.run;
    return !!(run && m.online && m.map === run.dungeon_map);
  }

  function tankOnDungeonMap(t) {
    const mem = ((data && data.members) || []).find((m) => m.guid === t.guid);
    return !!mem && onDungeonMap(mem);
  }

  function setNotes(items) {
    const box = $("dv-notes");
    box.textContent = "";
    for (const [text, cls] of items) box.appendChild(h("span", `dv-note ${cls || ""}`, text));
  }

  // ---- summary -----------------------------------------------------------

  function renderSummary() {
    const run = data && data.run;
    const notes = [];
    if (!data) return;
    if (data.db_ok === false) notes.push(["DB query failed: showing last known data", "bad"]);
    if (data.positions_age_sec !== null && data.positions_age_sec > 30) {
      notes.push([`positions stale ${Math.round(data.positions_age_sec)} s`, "warn"]);
    }
    if (!run) {
      $("dv-opp").textContent = "—";
      $("dv-state").textContent = "no run on record";
      $("dv-state").className = "dv-v";
      $("dv-outcome").textContent = "—";
      $("dv-bosses").textContent = "—";
      $("dv-deaths").textContent = "—";
      $("dv-elapsed").textContent = "—";
      $("dv-map-badge").textContent = "—";
      setNotes(notes);
      return;
    }
    $("dv-opp").textContent = `#${run.id}`;
    const st = $("dv-state");
    st.textContent = run.state;
    st.className = "dv-v " + (run.live ? "live" : (run.state === "completed" ? "ok" : "bad"));
    $("dv-bosses").textContent = `${run.boss_killed} / ${run.boss_total}`;
    $("dv-deaths").textContent = String(data.death_count ?? run.death_count ?? 0);
    const ended = run.ended_at ? ` at ${fmtClock(run.ended_at)}` : "";
    $("dv-outcome").textContent = `${run.outcome_reason || "—"}${ended}`;
    $("dv-map-badge").textContent = MAP_NAMES[run.dungeon_map] || `map ${run.dungeon_map}`;
    if (run.bound_source !== "log") {
      notes.push(["bind time from created_at (no bind line in log tail)", "warn"]);
    }
    if (run.live) notes.push(["live", "ok"]);
    setNotes(notes);
    tickElapsed();
  }

  function tickElapsed() {
    const run = data && data.run;
    if (!run || run.elapsed_sec === null || run.elapsed_sec === undefined) {
      $("dv-elapsed").textContent = "—";
      return;
    }
    $("dv-elapsed").textContent = fmtDur(adj(run.elapsed_sec));
  }

  // ---- map ---------------------------------------------------------------

  function renderMap() {
    const svg = $("dv-svg");
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    const route = data && data.route;
    const wps = (route && route.waypoints) || [];
    // Only members on the dungeon's own map share its coordinate space; corpse runs etc. are excluded.
    const mems = ((data && data.members) || []).filter((m) => onDungeonMap(m) && m.x !== null && m.y !== null);
    // WoW x is north and y is west: screen-x = -y, screen-y = -x (reads like the in-game map).
    const toScreen = (x, y) => ({ sx: -y, sy: -x });
    const pts = [];
    for (const w of wps) pts.push(toScreen(w.x, w.y));
    for (const m of mems) pts.push(toScreen(m.x, m.y));
    if (!pts.length) {
      svg.setAttribute("viewBox", "0 0 100 100");
      const t = svgEl("text", { x: 50, y: 50, "text-anchor": "middle", fill: "#8f9bb0", "font-size": 5 });
      t.textContent = "No positions yet";
      svg.appendChild(t);
      return;
    }
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const p of pts) {
      minX = Math.min(minX, p.sx); maxX = Math.max(maxX, p.sx);
      minY = Math.min(minY, p.sy); maxY = Math.max(maxY, p.sy);
    }
    // Auto-fit: keep at least a 40 yd box and pad so markers are never clipped.
    const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
    const w = Math.max(maxX - minX, 40), hgt = Math.max(maxY - minY, 40);
    const pad = 0.14 * Math.max(w, hgt) + 6;
    const vbX = cx - w / 2 - pad, vbY = cy - hgt / 2 - pad;
    const vbW = w + 2 * pad, vbH = hgt + 2 * pad;
    svg.setAttribute("viewBox", `${vbX} ${vbY} ${vbW} ${vbH}`);
    const u = Math.max(w, hgt) / 100;

    // Route polyline in waypoint order.
    if (wps.length > 1) {
      const d = wps.map((wp) => { const p = toScreen(wp.x, wp.y); return `${p.sx},${p.sy}`; }).join(" ");
      svg.appendChild(svgEl("polyline", {
        points: d, fill: "none", stroke: "#2b3550", "stroke-width": 0.35 * u,
        "stroke-dasharray": `${1.2 * u} ${1.2 * u}`,
      }));
    }

    // Boss waypoints: killed ones greyed.
    for (const wp of wps) {
      const p = toScreen(wp.x, wp.y);
      const g = svgEl("g", { class: wp.killed ? "wp killed" : "wp" });
      const title = svgEl("title", {});
      title.textContent = `${wp.name}${wp.killed ? " (killed)" : ""}`;
      g.appendChild(title);
      g.appendChild(svgEl("circle", {
        cx: p.sx, cy: p.sy, r: 1.3 * u,
        fill: wp.killed ? "#2a3242" : "#161d2b",
        stroke: wp.killed ? "#5a6478" : "#d6b25e",
        "stroke-width": 0.35 * u,
      }));
      const label = svgEl("text", {
        x: p.sx + 2 * u, y: p.sy - 1.4 * u,
        "font-size": 2.9 * u,
        fill: wp.killed ? "#6b7385" : "#f2d480",
      });
      label.textContent = wp.name;
      g.appendChild(label);
      svg.appendChild(g);
    }

    // Members: role colour, red ring in combat, grey X when dead.
    for (const m of mems) {
      const p = toScreen(m.x, m.y);
      const g = svgEl("g", { class: "member" });
      const title = svgEl("title", {});
      title.textContent = `${m.name}: hp ${m.hp ?? "?"}${m.dead ? " (dead)" : ""}${m.combat ? " (combat)" : ""}`;
      g.appendChild(title);
      if (m.combat && !m.dead) {
        g.appendChild(svgEl("circle", {
          cx: p.sx, cy: p.sy, r: 2.3 * u, fill: "none", stroke: "#e05c5c", "stroke-width": 0.5 * u,
        }));
      }
      g.appendChild(svgEl("circle", {
        cx: p.sx, cy: p.sy, r: 1.6 * u,
        fill: m.dead ? "#4a5366" : (ROLE_COLOR[m.role] || "#8f9bb0"),
        stroke: "#0b1019", "stroke-width": 0.3 * u,
      }));
      if (m.dead) {
        const k = 1.1 * u;
        const xs = { stroke: "#c9d1de", "stroke-width": 0.5 * u, "stroke-linecap": "round" };
        g.appendChild(svgEl("line", { x1: p.sx - k, y1: p.sy - k, x2: p.sx + k, y2: p.sy + k, ...xs }));
        g.appendChild(svgEl("line", { x1: p.sx - k, y1: p.sy + k, x2: p.sx + k, y2: p.sy - k, ...xs }));
      }
      const label = svgEl("text", { x: p.sx + 2.6 * u, y: p.sy + 1.2 * u, "font-size": 3 * u, fill: "#e6ebf2" });
      label.textContent = m.name;
      g.appendChild(label);
      svg.appendChild(g);
    }
  }

  // ---- tank panel --------------------------------------------------------

  function kv(dl, key, val) {
    dl.appendChild(h("dt", null, key));
    dl.appendChild(h("dd", "mono", val));
  }

  function renderTank() {
    const body = $("dv-tank-body");
    const gateBox = $("dv-gate");
    const stallBox = $("dv-stall");
    body.textContent = "";
    gateBox.textContent = "";
    stallBox.hidden = true;
    stallBox.textContent = "";
    const t = data && data.tank;
    $("dv-tank-name").textContent = t ? t.name : "—";
    if (!t) {
      body.appendChild(h("div", "dv-empty", "No tank in this run."));
      return;
    }

    const dl = h("dl", "dv-kv-list dv-kv");
    const dec = t.decision;
    if (dec) {
      kv(dl, "Target", dec.target || "none");
      kv(dl, "Target distance", `${fmtNum(dec.targetDist, 1)} yd`);
      kv(dl, "Lead", dec.lead ? "yes" : "no");
      kv(dl, "Owner grouped", dec.ownerGrouped ? "yes" : "no");
      kv(dl, "Peek", dec.peek ? "yes" : "no");
      kv(dl, "Waypoint", fmtXYZ(dec.wp));
      kv(dl, "Position", fmtXYZ(dec.pos));
      kv(dl, "Combat", dec.combat ? "yes" : "no");
      kv(dl, "Decision age", fmtSecAgo(adj(dec.age_sec)));
    } else {
      kv(dl, "Decision", "no lead decision logged in this run yet");
    }
    const movedNow = t.moved_ago_sec === null || t.moved_ago_sec === undefined ? null : adj(t.moved_ago_sec);
    kv(dl, "Last moved", movedNow === null ? "—" : `${fmtSecAgo(movedNow)} ago`);
    body.appendChild(dl);

    // Stall: out of combat, alive, and no position change for more than STALL_SEC (live runs only).
    const stallNow = isLive() && tankOnDungeonMap(t) && movedNow !== null && !t.combat && !t.dead && movedNow > STALL_SEC;
    if (stallNow) {
      stallBox.hidden = false;
      stallBox.textContent = `STALL: ${t.name} has not moved for ${fmtSecAgo(movedNow)} while out of combat`;
    }

    const gate = t.gate;
    if (gate) {
      const sameNow = isLive() && gate.same_reason_sec !== null ? adj(gate.same_reason_sec) : gate.same_reason_sec;
      const stuck = isLive() && sameNow !== null && sameNow > STALL_SEC;
      gateBox.className = "dv-gate" + (stuck ? " warn" : "");
      gateBox.appendChild(h("div", "dv-gate-reason mono", `ready gate: ${gate.reason}`));
      const line = h("div", "dv-warn-text", "");
      line.textContent = `same reason for ${fmtSecAgo(sameNow)}` +
        (stuck ? "  (stuck > 60 s)" : "") +
        `  ·  last gate line ${fmtSecAgo(adj(gate.age_sec))} ago`;
      gateBox.appendChild(line);
      if (!stuck) line.className = "muted";
      const f = gate.fields || {};
      const keys = Object.keys(f);
      if (keys.length) {
        gateBox.appendChild(h("div", "dv-gate-fields mono", keys.map((k) => `${k}=${f[k]}`).join("  ")));
      }
    } else {
      gateBox.className = "dv-gate";
      gateBox.appendChild(h("div", "muted", "No ready-gate line logged in this run yet."));
    }
  }

  // ---- members -----------------------------------------------------------

  function renderMembers() {
    const box = $("dv-members");
    box.textContent = "";
    const mems = (data && data.members) || [];
    const online = mems.filter((m) => m.online).length;
    $("dv-mem-note").textContent = mems.length ? `${online} / ${mems.length} online` : "";
    if (!mems.length) {
      box.appendChild(h("div", "dv-empty", "No members for this run."));
      return;
    }
    for (const m of mems) {
      const cls = ["dv-member"];
      if (m.dead) cls.push("dead");
      if (m.combat && !m.dead) cls.push("combat");
      if (!m.online) cls.push("offline");
      const outside = !!(data.run && m.online && m.map !== data.run.dungeon_map);
      if (outside) cls.push("outside");
      const card = h("div", cls.join(" "));

      const head = h("div", "dv-m-head");
      head.appendChild(h("span", "dv-m-name", m.name));
      head.appendChild(h("span", "badge", ROLE_LABEL[m.role] || m.role || "—"));
      card.appendChild(head);

      const mapName = m.map === null || m.map === undefined ? "—" : (MAP_NAMES[m.map] || `map ${m.map}`);
      card.appendChild(h("div", "dv-m-sub", `${m.class} · L${m.level} · ${mapName}`));

      const hpRow = h("div", "dv-hp-row");
      const cur = m.hp === null || m.hp === undefined ? "—" : String(m.hp);
      const max = m.hp_max_seen || 0;
      const left = h("span", "cur mono", `HP ${cur}`);
      const right = h("span", "mono", max ? `max seen ${max}` : "");
      hpRow.appendChild(left);
      hpRow.appendChild(right);
      card.appendChild(hpRow);

      const hp = h("div", "dv-hp");
      const track = h("div", "bar-bg");
      const fill = h("div");
      const frac = max && m.hp !== null && m.hp !== undefined ? Math.max(0, Math.min(1, m.hp / max)) : 0;
      let tone = "";
      if (frac > 0.6) tone = " hi";
      else if (frac > 0.3) tone = " mid";
      fill.className = `bar-fill hp${tone}`;
      fill.style.width = `${Math.round(frac * 100)}%`;
      track.appendChild(fill);
      hp.appendChild(track);
      card.appendChild(hp);

      const badges = h("div", "dv-badges");
      if (m.combat && !m.dead) badges.appendChild(h("span", "dv-chip combat", "combat"));
      if (m.dead) badges.appendChild(h("span", "dv-chip dead", "dead"));
      if (!m.online) badges.appendChild(h("span", "dv-chip offline", "offline"));
      if (outside) badges.appendChild(h("span", "dv-chip outside", `outside: ${MAP_NAMES[m.map] || `map ${m.map}`}`));
      if (badges.childNodes.length) card.appendChild(badges);

      const last = h("div", "dv-m-last", m.last_line || "no log line in window");
      last.title = m.last_line || "";
      card.appendChild(last);
      box.appendChild(card);
    }
  }

  // ---- deaths and feed ---------------------------------------------------

  function renderDeaths() {
    const list = $("dv-deaths-list");
    list.textContent = "";
    const deaths = (data && data.deaths) || [];
    const total = (data && data.death_count) || 0;
    $("dv-death-note").textContent = total ? `${total} total` : "";
    if (!deaths.length) {
      list.appendChild(h("li", "dv-empty", "No deaths since bind."));
      return;
    }
    for (const d of deaths) {
      const li = h("li", "dv-death");
      li.appendChild(h("span", "t mono", fmtClock(d.at)));
      const who = h("span", "who", d.name || "unknown");
      li.appendChild(who);
      const by = d.killer ? `killed by ${d.killer}${d.zone ? ` (${d.zone})` : ""}` : (d.summary || "");
      li.appendChild(h("span", "by", by));
      list.appendChild(li);
    }
    if (total > deaths.length) list.appendChild(h("li", "dv-empty", `+${total - deaths.length} older`));
  }

  function renderFeed() {
    const box = $("dv-feed");
    const lines = (data && data.feed) || [];
    const key = lines.join("\n");
    if (key === feedKey) return;
    feedKey = key;
    box.textContent = "";
    if (!lines.length) {
      box.appendChild(h("span", "fl muted", "no matching log lines in this run window"));
      return;
    }
    for (const text of lines) {
      let cls = "fl";
      if (text.indexOf("[CompanionCoop]") !== -1) cls += " coop";
      if (text.indexOf("finalized") !== -1) cls += " final";
      const row = h("span", cls, text);
      box.appendChild(row);
      box.appendChild(document.createTextNode("\n"));
    }
  }

  // ---- poll loop ---------------------------------------------------------

  function setDot(ok) {
    $("dv-dot").className = ok ? "live-dot" : "live-dot stale";
  }

  function renderAll() {
    renderSummary();
    renderMap();
    renderTank();
    renderMembers();
    renderDeaths();
    renderFeed();
  }

  async function poll() {
    try {
      const r = await fetch("/api/dungeon", { cache: "no-store", credentials: "same-origin" });
      if (r.status === 401) {
        setDot(false);
        setNotes([["authentication required for /api/dungeon", "bad"]]);
      } else if (!r.ok) {
        setDot(false);
        setNotes([[`HTTP ${r.status} from /api/dungeon`, "bad"]]);
      } else {
        const body = await r.json();
        if (body && body.ok === false) {
          setDot(false);
          setNotes([["dungeon view unavailable", "bad"]]);
        } else {
          data = body;
          recvAt = Date.now();
          errShown = false;
          setDot(true);
          renderAll();
        }
      }
    } catch (_err) {
      setDot(false);
      errShown = true;
      setNotes([["offline: retrying", "bad"]]);
    } finally {
      setTimeout(poll, POLL_MS);
    }
  }

  function tick() {
    const now = new Date();
    $("dv-clock").textContent = now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    if (data) {
      tickElapsed();
      renderTank();
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    tick();
    setInterval(tick, TICK_MS);
    poll();
  });
})();
