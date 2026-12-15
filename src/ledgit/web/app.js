"use strict";
/* Ledgit PWA table editor. Plain JS, no build step. All DOM is built with textContent and createElement, so record data can never inject markup. */
(function () {
  var state = { collections: [], name: null, schema: null, records: [], total: 0, sort: "", q: "", editing: null, online: true, historyId: null };
  var $ = function (id) { return document.getElementById(id); };

  function h(tag, attrs, children) {
    var el = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") el.textContent = attrs[k];
      else if (k.indexOf("on") === 0) el.addEventListener(k.slice(2), attrs[k]);
      else if (attrs[k] !== false && attrs[k] != null) el.setAttribute(k, attrs[k] === true ? "" : attrs[k]);
    });
    (children || []).forEach(function (c) { el.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return el;
  }

  var toastTimer;
  function toast(msg) {
    var t = $("toast");
    t.textContent = msg; t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.classList.remove("show"); }, 3000);
  }

  function setOnline(ok) {
    state.online = ok;
    var pill = $("status");
    pill.hidden = ok;
    pill.textContent = "offline - read only";
    ["btn-new", "btn-save", "btn-delete"].forEach(function (id) { $(id).disabled = !ok; });
  }

  /* ---------- API ---------- */
  function api(path, opts, retried) {
    opts = opts || {};
    var headers = { Accept: "application/json" };
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    var token = localStorage.getItem("ledgit-token");
    if (token) headers.Authorization = "Bearer " + token;
    return fetch(path, { method: opts.method || "GET", headers: headers, body: opts.body === undefined ? undefined : JSON.stringify(opts.body) })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (data) {
          if (res.status === 401 && !retried) {
            var t = window.prompt("This Ledgit server needs an access token:");
            if (t) { localStorage.setItem("ledgit-token", t); return api(path, opts, true); }
          }
          if (res.status === 503 && data.error === "offline") { setOnline(false); }
          if (!res.ok) { var e = new Error(data.error || ("HTTP " + res.status)); e.errors = data.errors; e.status = res.status; throw e; }
          if (opts.method && opts.method !== "GET") setOnline(true);
          else if (!state.online && navigator.onLine) setOnline(true);
          return data;
        });
      }, function (err) { setOnline(false); throw err; });
  }

  /* ---------- table ---------- */
  function columns() {
    var cols = ["id"];
    var props = (state.schema && state.schema.properties) || {};
    Object.keys(props).forEach(function (k) { if (cols.indexOf(k) < 0) cols.push(k); });
    state.records.forEach(function (r) { Object.keys(r).forEach(function (k) { if (cols.indexOf(k) < 0) cols.push(k); }); });
    return cols;
  }

  function show(v) {
    if (v === undefined || v === null) return "";
    if (typeof v === "boolean") return v ? "yes" : "no";
    if (Array.isArray(v)) return v.map(show).join(", ");
    if (typeof v === "object") return JSON.stringify(v);
    return String(v);
  }

  function renderTable() {
    var cols = columns();
    var head = $("grid").tHead; head.textContent = "";
    var tr = h("tr");
    cols.forEach(function (c) {
      var th = h("th", { text: c, scope: "col", tabindex: "0" });
      var s = state.sort;
      if (s === c) th.setAttribute("aria-sort", "ascending");
      if (s === "-" + c) th.setAttribute("aria-sort", "descending");
      var toggle = function () { state.sort = state.sort === c ? "-" + c : c; load(); };
      th.addEventListener("click", toggle);
      th.addEventListener("keydown", function (e) { if (e.key === "Enter") toggle(); });
      tr.appendChild(th);
    });
    head.appendChild(tr);
    var body = $("grid").tBodies[0]; body.textContent = "";
    state.records.forEach(function (rec) {
      var row = h("tr", { tabindex: "0" });
      cols.forEach(function (c) {
        var text = show(rec[c]);
        var td = h("td", { "data-label": c, "class": text ? "" : "blank" }, [h("span", { text: text })]);
        row.appendChild(td);
      });
      var open = function () { openEditor(rec); };
      row.addEventListener("click", open);
      row.addEventListener("keydown", function (e) { if (e.key === "Enter") open(); });
      body.appendChild(row);
    });
    $("empty").hidden = state.records.length > 0 || !!state.q;
    $("count").textContent = state.total + " record" + (state.total === 1 ? "" : "s") + (state.q ? " matching" : "");
  }

  function load() {
    if (!state.name) return Promise.resolve();
    var qs = "?sort=" + encodeURIComponent(state.sort) + (state.q ? "&q=" + encodeURIComponent(state.q) : "");
    return api("/api/collections/" + encodeURIComponent(state.name) + "/records" + qs).then(function (d) {
      state.records = d.records; state.total = d.total; renderTable();
    }).catch(function (e) { toast(e.message); });
  }

  function selectCollection(name) {
    state.name = name; state.sort = ""; state.q = ""; $("search").value = "";
    var c = state.collections.filter(function (x) { return x.name === name; })[0];
    state.schema = c ? c.schema : null;
    return load();
  }

  function init() {
    return api("/api/collections").then(function (cols) {
      state.collections = cols;
      var sel = $("collection"); sel.textContent = "";
      cols.forEach(function (c) { sel.appendChild(h("option", { value: c.name, text: c.name + " (" + c.count + ")" })); });
      if (cols.length) return selectCollection(state.name && cols.some(function (c) { return c.name === state.name; }) ? state.name : cols[0].name);
      $("empty").hidden = false; $("empty").textContent = "No collections yet. Create one with: ledgit create <name>";
    }).catch(function (e) { toast(e.message); });
  }

  /* ---------- editor ---------- */
  function typeOf(prop) {
    var t = prop && prop.type;
    if (Array.isArray(t)) t = t.filter(function (x) { return x !== "null"; })[0];
    return t || "string";
  }

  function fieldFor(key, prop, value, required, isNew) {
    var t = typeOf(prop), id = "f-" + key, input;
    var wrap = h("div", { "class": "field" + (t === "boolean" ? " check" : "") });
    var label = h("label", { "for": id }, [key + (prop && prop.title ? " (" + prop.title + ")" : ""), required ? h("span", { "class": "req", text: " *" }) : ""]);
    if (prop && prop.enum) {
      input = h("select", { id: id }, [h("option", { value: "", text: "-" })].concat(prop.enum.map(function (o) { return h("option", { value: String(o), text: String(o) }); })));
      input.value = value === undefined ? "" : String(value);
    } else if (t === "boolean") {
      input = h("input", { id: id, type: "checkbox" }); input.checked = value === true;
    } else if (t === "integer" || t === "number") {
      input = h("input", { id: id, type: "number", inputmode: t === "integer" ? "numeric" : "decimal", step: t === "integer" ? "1" : "any" });
      input.value = value === undefined ? "" : value;
    } else if (t === "array" || t === "object") {
      var simple = t === "array" && prop.items && (prop.items.type === "string" || prop.items.type === undefined);
      input = h(simple ? "input" : "textarea", { id: id, rows: "3", placeholder: simple ? "comma, separated, values" : "JSON" });
      input.value = value === undefined ? "" : simple ? (value || []).join(", ") : JSON.stringify(value, null, 2);
      input.dataset.kind = simple ? "list" : "json";
    } else if (prop && prop.maxLength > 160) {
      input = h("textarea", { id: id, rows: "4" }); input.value = value === undefined ? "" : value;
    } else {
      var type = prop && prop.format === "date" ? "date" : prop && prop.format === "email" ? "email" : "text";
      input = h("input", { id: id, type: type, autocomplete: "off" }); input.value = value === undefined ? "" : value;
      if (key === "id") { input.readOnly = !isNew; if (isNew) input.placeholder = "auto-generated if empty"; }
    }
    input.dataset.key = key; input.dataset.type = t;
    wrap.appendChild(label); wrap.appendChild(input);
    return wrap;
  }

  function openEditor(rec) {
    state.editing = rec ? rec.id : null;
    var isNew = !rec; rec = rec || {};
    $("editor-title").textContent = isNew ? "New record in " + state.name : "Edit " + state.name + "/" + rec.id;
    $("btn-delete").hidden = isNew; $("btn-rec-history").hidden = isNew;
    $("errors").textContent = "";
    var box = $("fields"); box.textContent = "";
    var props = (state.schema && state.schema.properties) || {};
    var required = (state.schema && state.schema.required) || [];
    var keys = columns();
    keys.forEach(function (k) { box.appendChild(fieldFor(k, props[k], rec[k], required.indexOf(k) >= 0, isNew)); });
    state.original = rec;
    $("editor").showModal();
  }

  function collect() {
    var rec = {};
    Object.keys(state.original || {}).forEach(function (k) { rec[k] = state.original[k]; });
    var bad = [];
    $("fields").querySelectorAll("[data-key]").forEach(function (el) {
      var k = el.dataset.key, t = el.dataset.type, v;
      if (el.type === "checkbox") { rec[k] = el.checked; return; }
      v = el.value.trim();
      if (v === "") { delete rec[k]; return; }
      if (t === "integer") rec[k] = parseInt(v, 10);
      else if (t === "number") rec[k] = parseFloat(v);
      else if (el.dataset.kind === "list") rec[k] = v.split(",").map(function (s) { return s.trim(); }).filter(Boolean);
      else if (el.dataset.kind === "json") { try { rec[k] = JSON.parse(v); } catch (e) { bad.push(k + ": invalid JSON"); } }
      else rec[k] = v;
    });
    return { rec: rec, bad: bad };
  }

  function save(ev) {
    ev.preventDefault();
    var c = collect();
    if (c.bad.length) { showErrors(c.bad); return; }
    var base = "/api/collections/" + encodeURIComponent(state.name) + "/records";
    var p = state.editing !== null && state.editing !== undefined
      ? api(base + "/" + encodeURIComponent(state.editing), { method: "PUT", body: c.rec })
      : api(base, { method: "POST", body: c.rec });
    p.then(function (res) {
      $("editor").close(); toast("Saved as commit " + String(res.commit).slice(0, 7)); return init();
    }).catch(function (e) { showErrors(e.errors || [e.message]); });
  }

  function showErrors(list) {
    var ul = $("errors"); ul.textContent = "";
    list.forEach(function (m) { ul.appendChild(h("li", { text: m })); });
  }

  function remove() {
    if (!window.confirm("Delete " + state.name + "/" + state.editing + "? You can roll it back from History.")) return;
    api("/api/collections/" + encodeURIComponent(state.name) + "/records/" + encodeURIComponent(state.editing), { method: "DELETE" })
      .then(function (res) { $("editor").close(); toast("Deleted in commit " + String(res.commit).slice(0, 7)); return init(); })
      .catch(function (e) { showErrors([e.message]); });
  }

  /* ---------- history / diff / rollback ---------- */
  function openHistory(recordId) {
    state.historyId = recordId || null;
    $("history-title").textContent = "History: " + state.name + (recordId ? "/" + recordId : "");
    $("diff").hidden = true;
    var list = $("commits"); list.textContent = "";
    var qs = "?collection=" + encodeURIComponent(state.name) + (recordId ? "&id=" + encodeURIComponent(recordId) : "") + "&limit=30";
    api("/api/history" + qs).then(function (entries) {
      if (!entries.length) list.appendChild(h("li", { text: "No commits yet.", "class": "muted" }));
      entries.forEach(function (e) {
        var meta = new Date(e.date).toLocaleString() + " - " + e.author + (e.action ? " - " + e.action : "");
        var li = h("li", {}, [
          h("span", { "class": "sha", text: e.short }),
          h("span", { "class": "msg" }, [e.message, h("small", { text: meta })]),
          h("button", { type: "button", text: "Diff", onclick: function () { showDiff(e.commit); } }),
          h("button", { type: "button", text: "Roll back", "class": "danger", onclick: function () { rollback(e); } })
        ]);
        list.appendChild(li);
      });
      if (!$("history").open) $("history").showModal();
    }).catch(function (e) { toast(e.message); });
  }

  function showDiff(sha) {
    api("/api/diff?rev=" + sha + "&collection=" + encodeURIComponent(state.name)).then(function (d) {
      var lines = [];
      Object.keys(d.collections).forEach(function (name) {
        var c = d.collections[name];
        c.added.forEach(function (r) { lines.push("+ " + name + "/" + r.id + "  " + JSON.stringify(r)); });
        c.removed.forEach(function (r) { lines.push("- " + name + "/" + r.id + "  " + JSON.stringify(r)); });
        c.changed.forEach(function (x) {
          lines.push("~ " + name + "/" + x.id);
          Object.keys(x.fields).forEach(function (f) { lines.push("    " + f + ": " + JSON.stringify(x.fields[f][0]) + " -> " + JSON.stringify(x.fields[f][1])); });
        });
      });
      var pre = $("diff"); pre.textContent = lines.length ? lines.join("\n") : "No record changes in this commit for " + state.name + "."; pre.hidden = false;
    }).catch(function (e) { toast(e.message); });
  }

  function rollback(e) {
    var what = state.historyId ? "record " + state.name + "/" + state.historyId : "collection " + state.name;
    if (!window.confirm("Restore " + what + " to how it was at " + e.short + "? This adds a new commit; nothing is lost.")) return;
    var body = { commit: e.commit, collection: state.name };
    if (state.historyId) body.id = state.historyId;
    api("/api/rollback", { method: "POST", body: body }).then(function (res) {
      toast(res.changed ? "Rolled back in commit " + String(res.commit).slice(0, 7) : "Already in that state");
      return init().then(function () { return openHistory(state.historyId); });
    }).catch(function (err) { toast(err.message); });
  }

  /* ---------- wiring ---------- */
  var searchTimer;
  $("collection").addEventListener("change", function (e) { selectCollection(e.target.value); });
  $("search").addEventListener("input", function (e) {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(function () { state.q = e.target.value.trim(); load(); }, 200);
  });
  $("btn-new").addEventListener("click", function () { openEditor(null); });
  $("btn-history").addEventListener("click", function () { openHistory(null); });
  $("btn-rec-history").addEventListener("click", function () { var id = state.editing; $("editor").close(); openHistory(id); });
  $("btn-history-close").addEventListener("click", function () { $("history").close(); });
  $("btn-cancel").addEventListener("click", function () { $("editor").close(); });
  $("btn-delete").addEventListener("click", remove);
  $("form").addEventListener("submit", save);
  window.addEventListener("online", function () { init(); });
  window.addEventListener("offline", function () { setOnline(false); });

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", function () { navigator.serviceWorker.register("sw.js").catch(function () {}); });
  }
  setOnline(navigator.onLine);
  init();
})();
