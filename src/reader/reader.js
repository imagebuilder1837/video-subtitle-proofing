"use strict";
(() => {
  const $ = (id) => document.getElementById(id);
  const db = JSON.parse($("archive").textContent);
  $("archive").remove();
  const modes = { D: "声画差异", L: "逐句对照", N: "编者注", R: "草稿改动" };
  const active = Object.keys(modes).filter((k) => db[k].length);
  const firstMode = active[0] || "L";
  const supplementary = new Map(db.S.map((z) => [z.id, z.lines[0]]));
  let rawOpen = false,
    legacy = null;
  const rows = new Map(),
    pages = {},
    catalog = {},
    counts = {},
    kinds = {};
  const enc = (raw) =>
    String(raw == null ? "" : raw).replace(
      /[&<>"']/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[c],
    );
  const file = (path) => path.split("/").map(encodeURIComponent).join("/");
  const pad = (v, n = 2) => String(v).padStart(n, "0");
  const epn = (i) => pad(i, 3);
  const nfmt = (v) => Number(v).toLocaleString("zh-CN");
  const tc = (u, frac = true) => {
    const v = Math.round(100 * u),
      h = Math.floor(v / 360000);
    return (
      (h ? pad(h) + ":" : "") +
      pad(Math.floor(v / 6000) % 60) +
      ":" +
      pad(Math.floor(v / 100) % 60) +
      (frac ? "." + pad(v % 100) : "")
    );
  };
  const length = (a, b) => tc(a) + " – " + tc(b);
  const opt = (k, v) =>
    '<option value="' + enc(k) + '">' + enc(v) + "</option>";
  const clean = (s) =>
    String(s || "")
      .normalize("NFKC")
      .toLowerCase()
      .replace(/[\p{P}\p{Z}\s>]+/gu, "");
  const trimTo = (s, n = 44) =>
    Array.from(s || "").length > n
      ? Array.from(s).slice(0, n).join("") + "…"
      : s;
  const label = (z) =>
    z.g
      ? '<span class="tag ' + enc(z.g) + '">' + enc(z.kind) + "</span>"
      : '<span class="tag">' + enc(z.kind) + "</span>";
  const supl = (z) =>
    z.ins || (z.add && z.kind !== "原声补录")
      ? '<span class="tag sup">补录</span>'
      : "";
  const lookup = (z) =>
    z.id[0] === "L" ? [z] : (z.lines || []).map((k) => rows.get(k));
  for (const mode in modes) {
    counts[mode] = nfmt(db[mode].length);
    kinds[mode] = [...new Set(db[mode].map((z) => z.kind))];
  }
  const groups = {
    D: [
      ["", "全部歧义"],
      ["A", "专名与事实"],
      ["B", "语义"],
    ],
    L: [
      ["", "全部"],
      ...kinds.L.map((kind) => ["source:" + kind, kind]),
      ["supp", "含补录"],
      ["head", "章题和图表"],
      ["rel", "有声画记录"],
    ],
    N: [
      ["", "全部依据"],
      ["资料核对", "资料核对"],
      ["片内互证", "片内互证"],
    ],
    R: [
      ["", "全部"],
      ["文字改动", "文字改动"],
      ["成稿增加", "成稿增加"],
      ["成稿删去", "成稿删去"],
    ],
  };
  function matches(z, val) {
    if (!val) return true;
    if (val.startsWith("source:")) return z.kind === val.slice(7);
    if (val === "supp") return !!(z.ins || z.add);
    if (val === "head") return !!z.headed;
    if (val === "rel") return z.refs.some((k) => k[0] === "D");
    return val === z.g || val === z.kind;
  }
  for (const m of db.meta) {
    catalog[m.i] = m;
    pages[m.i] = {};
    m.full = "";
    m.lines = [];
  }
  for (const z of db.L) {
    const m = catalog[z.i];
    z.refs = [];
    z.begin = m.full.length;
    m.full += clean(z.body);
    z.stop = m.full.length;
    m.lines.push(z);
    const extra = [];
    for (const [p, body] of z.parts || [[z.p, z.body]]) {
      const list = (pages[z.i][p] ||= []);
      if (!list.length) {
        for (const h of [
          ...(db.deco[z.i][p]?.heads || []),
          ...(db.deco[z.i][p]?.after || []),
        ]) {
          extra.push(h.name, h.original, ...(h.grid || []).flat());
          z.headed = true;
        }
      }
      list.push({ p, id: z.id, body, t: z.t });
    }
    z.q = [z.source, z.note, z.add, ...extra]
      .filter(Boolean)
      .map(clean)
      .join(" ");
    rows.set(z.id, z);
  }
  for (const mode of ["D", "R", "N"]) {
    for (const z of db[mode]) {
      rows.set(z.id, z);
      (z.lines || []).forEach((k) => rows.get(k).refs.push(z.id));
      z.q = (
        mode === "N"
          ? [z.body, z.note, ...z.links.map((v) => v[0])]
          : mode === "D"
            ? [z.s, z.a, z.ins, z.note, z.kind, z.ops]
            : [[z.op, z.old, z.oq].join(""), [z.np, z.new, z.nq].join("")]
      )
        .filter(Boolean)
        .map(clean)
        .join(" ");
    }
  }
  const eps = db.meta
    .map((m) =>
      opt(
        m.i,
        epn(m.i) +
          "　" +
          m.short +
          (m.state === "已校对" ? "" : " · " + m.state),
      ),
    )
    .join("");
  $("episode").innerHTML = opt(0, "全部 " + db.meta.length + " 篇") + eps;
  $("goEp").innerHTML = eps;
  $("byline").textContent =
    db.meta.length +
    " 篇 · " +
    nfmt(db.meta.reduce((s, x) => s + x.paras, 0)) +
    " 段 · 离线查阅";
  $("tabs").innerHTML = active
    .map(
      (k) =>
        '<button data-mode="' +
        k +
        '">' +
        modes[k] +
        "<b>" +
        counts[k] +
        "</b></button>",
    )
    .join("");
  let st = { mode: firstMode, ep: 0, filter: "", kind: "", query: "", at: 0 };
  let found = [],
    back = [],
    pageSize = 36,
    current = null,
    delay = 0,
    pass = 0;
  const media = window.matchMedia("(max-width:850px)");
  const listShow = (toggle) =>
    document.body.classList.toggle("showList", toggle && media.matches);
  media.addEventListener("change", () => listShow(false));
  function tabs() {
    const k = st.mode;
    $("tabs")
      .querySelectorAll("button")
      .forEach((el) => {
        el.hidden =
          !!st.ep &&
          !db[el.dataset.mode].some((z) => z.i === st.ep) &&
          el.dataset.mode !== k;
        el.classList.toggle("on", el.dataset.mode === k);
        el.setAttribute("aria-pressed", el.dataset.mode === k);
      });
    $("episode").value = st.ep;
    $("query").placeholder = {
      D: "搜索画面、口播、说明或编号",
      L: "搜索正文、原题或表格",
      N: "搜索原句、注释或出处",
      R: "搜索草稿或成稿中的改动",
    }[k];
    if ($("query").value !== st.query) $("query").value = st.query;
    $("category").hidden = k !== "D";
    $("category").innerHTML =
      opt("", k === "D" ? "全部类别" : "全部来源") +
      kinds[k].map((t) => opt(t, t)).join("");
    $("category").value = st.kind;
    $("saveTable").textContent =
      k === "L" && !st.ep ? "对照表目录" : "下载原表";
    $("saveTable").toggleAttribute("download", k !== "L" || !!st.ep);
    $("saveTable").hidden =
      !db[k].length || (!!st.ep && !catalog[st.ep].lines.length);
    $("saveTable").href =
      "对照/" +
      (k === "L"
        ? "逐句对照/" + (st.ep ? epn(st.ep) + ".tsv" : "")
        : modes[k] + ".tsv");
    $("saveTable").title = "导出完整原表，筛选条件只影响本页";
    $("modeHint").textContent = {
      D: "只列歧义",
      L: "按画面时间",
      N: "按正文顺序",
      R: "按成稿位置",
    }[k];
  }
  function filter(keep = "", n = 0) {
    clearTimeout(delay);
    const k = st.mode,
      q = clean(st.query),
      code = st.query.trim().toUpperCase().replace(/^#/, "");
    const isID = /^[DLRN]\d+(?:-\d*)?$/.test(code);
    const base = db[k].filter((z) => {
      if ((st.ep && z.i !== st.ep) || (st.kind && st.kind !== z.kind))
        return false;
      if (isID) return z.id.includes(code);
      if (!q || z.q.includes(q)) return true;
      if (k === "L")
        return catalog[z.i].full
          .slice(z.begin, z.stop + q.length - 1)
          .includes(q);
      return false;
    });
    const nums = groups[k].map(([v]) =>
      v ? base.reduce((a, z) => a + Number(matches(z, v)), 0) : base.length,
    );
    $("chips").innerHTML = groups[k]
      .map(
        ([v, s], j) =>
          '<button data-filter="' +
          enc(v) +
          '" class="' +
          (st.filter === v ? "on" : "") +
          '" aria-pressed="' +
          (st.filter === v) +
          '">' +
          enc(s) +
          "<i>" +
          nfmt(nums[j]) +
          "</i></button>",
      )
      .join("");
    found = st.filter ? base.filter((z) => matches(z, st.filter)) : base;
    $("hit").textContent =
      "匹配 " + nfmt(found.length) + (k === "R" ? " 组" : " 条");
    const ix = keep ? found.indexOf(rows.get(keep)) : -1;
    select(ix < 0 ? n : ix, true);
  }
  function setState(obj, keep = "", n = 0) {
    st = Object.assign(
      { mode: firstMode, ep: 0, filter: "", kind: "", query: "", at: 0 },
      obj,
    );
    tabs();
    filter(keep, n);
  }
  function mod(changes, keep = false) {
    back = [];
    setState({ ...st, ...changes }, keep && current ? current.id : "");
  }
  function reset() {
    back = [];
    setState({ mode: st.mode });
  }
  function visit(id, remember = true) {
    legacy = null;
    if (Object.hasOwn(db.history, id)) {
      const follow = (k) =>
        db.history[k] ? db.history[k].to.flatMap(follow) : [k];
      const targets = [...new Set(follow(id))];
      const i = Number(id.slice(1).split("-")[0]),
        original = db.history[id];
      legacy = { id, targets, ...original };
      id = targets[0] || near(i, original.t);
    }
    id = supplementary.get(id) || id;
    const z = rows.get(id);
    if (!z) return;
    if (legacy) legacy.focus = id;
    if (remember && current && current.id !== id) {
      back.push({ ...st, id: current.id, offset: $("reader").scrollTop });
      if (back.length > 32) back.shift();
    }
    const j = found.indexOf(z);
    if (j >= 0) select(j);
    else
      setState({ mode: id[0], ep: !remember && id[0] === "D" ? 0 : z.i }, id);
    listShow(false);
  }
  function previousList() {
    const v = back.pop();
    if (!v) return;
    const { id, offset, ...options } = v;
    setState(options, id);
    listShow(false);
    $("reader").scrollTop = offset;
  }
  const hi = (s, hl) => {
    if (!s) return '<span class="markgap">∅</span>';
    let h = "",
      p = 0;
    const u = Array.from(s);
    for (const [a, b] of hl || []) {
      h +=
        enc(u.slice(p, a).join("")) +
        "<mark>" +
        enc(u.slice(a, b).join("")) +
        "</mark>";
      p = b;
    }
    return h + enc(u.slice(p).join(""));
  };
  function markRev(z, key, context = true) {
    const a = key === "old" ? "o" : "n";
    return (
      (context ? enc(z[a + "p"]) : "") +
      "<mark>" +
      (enc(z[key]) || '<span class="markgap">∅</span>') +
      "</mark>" +
      (context ? enc(z[a + "q"]) : "")
    );
  }
  function itemRow(z, n) {
    let first,
      sub = "";
    if (st.mode === "D") {
      first = hi(z.s, z.hl[0]);
      sub = (z.g === "U" ? "听感" : "原声") + "　" + hi(z.a, z.hl[1]);
    } else if (st.mode === "N") {
      first = enc(z.body);
      sub = enc(z.note);
    } else if (st.mode === "L") {
      first = enc(z.body.replace(/^> /, "") || "〔与邻句合并〕");
      sub =
        (z.headed ? "〔章题或图表〕 " : "") +
        "第 " +
        (z.parts ? z.parts.map((x) => x[0]).join("、") : z.p) +
        " 段" +
        (z.refs.length ? "　关联 " + z.refs.length + " 条" : "");
    } else {
      first = markRev(z, "old");
      sub = "成稿　" + markRev(z, "new");
    }
    return (
      '<button class="record" data-num="' +
      n +
      '" title="' +
      enc(z.id + " · " + catalog[z.i].short) +
      '"><span class="rowtop"><span class="epno">' +
      epn(z.i) +
      "</span><time>" +
      tc(z.t) +
      '</time><span class="ml"></span>' +
      supl(z) +
      label(z) +
      "</span><p>" +
      first +
      '</p><span class="voice' +
      (z.g === "U" ? " uncertain" : "") +
      '">' +
      sub +
      "</span></button>"
    );
  }
  function draw(resetList) {
    const page = Math.floor(st.at / pageSize),
      num = Math.ceil(found.length / pageSize);
    if (resetList) {
      const start = pageSize * page;
      $("list").innerHTML = found.length
        ? found
            .slice(start, start + pageSize)
            .map((z, j) => itemRow(z, start + j))
            .join("")
        : '<p class="empty">当前筛选没有匹配项</p>';
      $("list").scrollTop = 0;
    }
    $("pageNo").textContent = (num ? page + 1 : 0) + " / " + num + " 页";
    $("pageBack").disabled = page <= 0;
    $("pageNext").disabled = page + 1 >= num;
    $("list")
      .querySelectorAll(".record")
      .forEach((el) => {
        const active = Number(el.dataset.num) === st.at;
        el.classList.toggle("active", active);
        el.setAttribute("aria-current", active ? "true" : "false");
        if (active && $("list").clientHeight)
          el.scrollIntoView({ block: "nearest" });
      });
  }
  function select(n, redraw = false) {
    const p = Math.floor(st.at / pageSize);
    st.at = Math.max(0, Math.min(found.length - 1, n));
    current = found[st.at] || null;
    if (legacy && legacy.focus !== current?.id) legacy = null;
    hideVideo(true);
    draw(redraw || p !== Math.floor(st.at / pageSize));
    $("prev").disabled = st.at === 0;
    $("next").disabled = st.at >= found.length - 1;
    $("cursor").textContent = (current ? st.at + 1 : 0) + " / " + found.length;
    $("noResult").querySelector("p").textContent =
      st.mode === "R" && st.ep && catalog[st.ep].draft === false
        ? "这篇直接从视频起稿。可在逐句对照里查看原片与成稿。"
        : "试试缩短关键词，或切换到逐句对照查全文。";
    const waiting = st.ep && !catalog[st.ep].lines.length;
    $("noResult").querySelector("h2").textContent = waiting
      ? catalog[st.ep].state
      : !db.L.length
        ? "等待校对"
        : "没有符合条件的记录";
    if (waiting || !db.L.length)
      $("noResult").querySelector("p").textContent = (
        waiting ? [catalog[st.ep]] : db.meta
      )
        .map((m) => epn(m.i) + "　" + m.short + " · " + m.state)
        .join("　");
    $("noResult").hidden = !!current;
    $("item").hidden = !current;
    $("historyBtn").hidden = !back.length;
    $("finalLink").hidden = !current;
    $("copy").hidden = !current;
    $("reader").scrollTop = 0;
    if (current) render(current);
    const hash = current ? "#" + (legacy?.id || current.id) : "";
    if (location.hash !== hash) {
      try {
        history.replaceState(null, "", location.href.split("#")[0] + hash);
      } catch (e) {
        location.replace(location.href.split("#")[0] + hash);
      }
    }
    document.title =
      (current ? current.id + " · " : "") + modes[st.mode] + " | " + db.name;
  }

  function pair(label, value, className = "", dense = false) {
    return (
      '<div class="pair ' +
      className +
      '"><span class="label">' +
      label +
      '</span><div class="txt' +
      (dense ? " dense" : "") +
      '">' +
      value +
      "</div></div>"
    );
  }
  const detail = (s, note) =>
    '<div class="detail"><span class="action">' +
    enc(s) +
    "</span>" +
    (note ? '<span class="textnote">' + enc(note) + "</span>" : "") +
    "</div>";
  const section = (name, sub = "", right = "") =>
    '<div class="subhead"><h3>' +
    name +
    '</h3><span class="muted">' +
    sub +
    '</span><span class="right">' +
    right +
    "</span></div>";
  const outLink = (path, title, cls = "small") =>
    '<a target="_blank" rel="noopener" class="' +
    cls +
    '" href="' +
    enc(path) +
    '">' +
    title +
    " ↗</a>";
  const loc = (v, title) =>
    '<a data-visit="' +
    v +
    '" class="link" href="#' +
    v +
    '">' +
    title +
    "</a>";
  function compare(z, m, cards) {
    let content = "",
      comment = "";
    if (st.mode === "D") {
      content =
        pair("画面摘录", hi(z.s, z.hl[0]), "", z.s.length > 48) +
        pair(
          z.g === "U" ? "听感待核" : "对应口播",
          hi(z.a, z.hl[1]),
          z.g === "U" ? "uncertain" : "new",
          z.a.length > 48,
        ) +
        detail(z.ops, z.note);
      if (z.g === "U")
        comment = "这处读音未能确定。可用慢速回放复听，正文不据此改字。";
      else if (z.ins) comment = "补录见成稿第 " + cards[0].p + " 段。";
      else if (
        z.lines &&
        lookup(z).some((y) => y.refs.some((x) => x[0] === "D" && x !== z.id))
      )
        comment =
          "同一处还有其他声画记录。口播栏主要标出这条差别，完整对照见下方关联记录。";
      if (z.repeat) comment += "　" + loc(z.repeat, "查看重播处");
    } else if (st.mode === "N") {
      content =
        pair("原句或句末", enc(z.body), "", z.body.length > 48) +
        pair("编者注", enc(z.note), "new", z.note.length > 48);
      comment = z.kind === "资料核对" ? "核对材料" : "片内依据";
    } else if (st.mode === "L") {
      content =
        pair(
          "画面文字",
          enc(z.source || "〔无对应字幕〕"),
          "",
          (z.source || "").length > 48,
        ) +
        pair(
          "成稿片段",
          enc(z.body.replace(/^> /, "") || "〔与邻句合并〕"),
          "new",
          z.body.length > 48,
        );
      if (z.kind === "纯口播")
        content =
          pair("对应口播", enc(z.voice)) + pair("成稿片段", enc(z.body), "new");
      if ("prior" in z)
        content =
          pair(
            z.kind === "纯口播" ? "对应口播" : "画面文字",
            enc(z.voice || z.source),
          ) +
          pair("当前成稿", enc(z.body), "new") +
          detail("上次确认", z.prior);
      if (z.supp?.length)
        for (const [frag, a, b] of z.supp)
          content += detail("据原声补入“" + frag + "”", length(a, b));
      if (z.note) content += detail("画面说明", z.note);
      for (const [a, b, why, source] of z.edits || [])
        content += detail(
          "订正　" + a + " → " + (b || "∅"),
          [why, source].filter(Boolean).join("　"),
        );
      comment =
        "prior" in z
          ? "上次确认的依据保留在关联记录中。"
          : z.kind === "纯口播"
            ? ""
            : "画面文字略去多数标点。正文按段落分句，原字形见视频截图。";
    } else {
      content =
        pair("草稿", markRev(z, "old"), "", (z.old || "").length > 37) +
        pair("成稿", markRev(z, "new"), "new", (z.new || "").length > 37);
      comment =
        "按字词对齐，∅ 表示此处空缺。" +
        (z.kind === "成稿删去"
          ? "删节处定位到相邻画面。"
          : "高亮内可能包含相邻改动之间的原字。") +
        "　" +
        outLink(file(m.draft), "打开草稿", "link");
    }
    $("cmp").innerHTML = content;
    $("noteExtra").innerHTML = comment
      ? '<p class="tipp">' + comment + "</p>"
      : "";
    if (st.mode === "N")
      $("noteExtra").innerHTML +=
        '<ol class="sourceInfo">' +
        z.links
          .map(
            ([caption, url]) =>
              "<li>" +
              (/^https?:\/\//i.test(url)
                ? outLink(url, enc(caption), "link")
                : enc(caption)) +
              "</li>",
          )
          .join("") +
        "</ol>";
  }

  const picture = (path) => file(db.cache + epn(current.i) + "/" + path);
  function checkPictures(z) {
    const hint = $("pictures").querySelector(".subhead .right");
    const count = $("pictures").querySelector(".subhead .muted");
    const total = $("pictures").querySelectorAll(".shot").length;
    let available = total;
    hint.hidden = true;
    for (const button of $("item").querySelectorAll("[data-zoom]")) {
      const shot = button.closest(".shot");
      const raw = shot?.querySelector("figcaption a[target]");
      const image = button.querySelector("img") || new Image();
      button.hidden = true;
      if (raw) raw.hidden = true;
      image.onload = () => {
        button.hidden = false;
        if (raw) raw.hidden = hint.hidden = false;
      };
      image.onerror = () => {
        const missing = document.createElement("span");
        missing.className = "tiny";
        const stamp = shot ? tc(z.t) : button.dataset.label.split("　")[0];
        missing.textContent = shot?.querySelector("time")
          ? "截图未缓存，请按时间回看原片"
          : "截图未缓存，请回看原片 " + stamp;
        if (shot) {
          button.remove();
          count.textContent = --available + "/" + total + " 张";
          if (!available && count.isConnected) {
            count.textContent = "缺少 " + total + " 张";
            $("pictures").querySelector(".pics").innerHTML =
              '<p class="absent">截图缓存缺失。可回放原片核对，刷新核对页时会重新提取。</p>';
          }
        }
        (raw || button).replaceWith(missing);
      };
      image.loading = "eager";
      if (!shot) image.src = button.dataset.zoom;
    }
  }
  function showPics(z, cards) {
    let shots = new Map();
    if (!cards.length)
      for (const path of z.pictures || [])
        shots.set(path, { name: "片尾画面" });
    for (const v of cards) {
      v.pictures.forEach((path, j) => {
        if (shots.has(path)) return;
        let name = v.kind;
        if (v.labels?.[j]) name = v.labels[j];
        else if (v.kind === "原声补录") name = "原声所在画面";
        shots.set(path, { name, v });
      });
    }
    const shotList = [...shots]
      .map(([path, { name, v }], j) => {
        const url = picture(path),
          top = v ? v.id + "　" + tc(v.t) + "　" + name : name;
        const title = enc(top);
        const target = v
          ? loc(v.id, v.id) + "<time>" + tc(v.t) + "</time>"
          : "";
        return (
          '<figure class="shot"><button data-zoom="' +
          url +
          '" data-label="' +
          title +
          '" aria-label="放大' +
          title +
          '"><img src="' +
          url +
          '" alt="' +
          title +
          '" ' +
          (j > 3 ? 'loading="lazy"' : "") +
          "></button><figcaption>" +
          target +
          "<span>" +
          enc(name) +
          "</span>" +
          outLink(url, "原图", "") +
          "</figcaption></figure>"
        );
      })
      .join("");
    const notes =
      st.mode === "L"
        ? []
        : [...new Set(cards.map((x) => x.note).filter(Boolean))].map(
            (n) => '<p class="rowNote">' + enc(n) + "</p>",
          );
    $("pictures").innerHTML =
      section(
        "视频截图",
        shots.size + " 张",
        '<span class="tiny">点击放大</span>',
      ) +
      '<div class="pics">' +
      shotList +
      "</div>" +
      notes.join("");
  }
  function formatted(plain, spans = [], start = 0, end = plain.length) {
    const cuts = new Set([end]);
    for (const [a, b] of spans) {
      if (start < a && a < end) cuts.add(a);
      if (start < b && b < end) cuts.add(b);
    }
    let html = "";
    for (const stop of [...cuts].sort((a, b) => a - b)) {
      let str = enc(plain.slice(start, stop).join(""));
      for (const [a, b, tag] of spans)
        if (
          start >= a &&
          stop <= b &&
          ["strong", "em", "s", "code"].includes(tag)
        )
          str = "<" + tag + ">" + str + "</" + tag + ">";
      html += str;
      start = stop;
    }
    return html;
  }
  function board(h) {
    const title = enc(h.name || (h.k === "table" ? "" : "分隔"));
    const controls = (h.images || [])
      .map(
        (path, j) =>
          '<button class="small" data-zoom="' +
          picture(path) +
          '" data-label="' +
          tc(h.shots?.[j] ?? h.t) +
          "　" +
          title +
          '">原图' +
          (h.images.length > 1 ? " " + (j + 1) : "") +
          "</button>",
      )
      .join("");
    const grid = (h.grid || [])
      .map((r, j) => {
        const tag = j === 0 ? "th" : "td";
        return (
          "<tr>" +
          r
            .map((s, col) => {
              const cell = formatted(Array.from(s), h.spans?.[j + "," + col]);
              return "<" + tag + ">" + cell + "</" + tag + ">";
            })
            .join("") +
          "</tr>"
        );
      })
      .join("");
    const illustration = h.url
      ? '<img style="max-width:100%" alt="' +
        title +
        '" src="' +
        enc(
          file(catalog[current.i].name.split("/").slice(0, -1).join("/")) +
            "/" +
            h.url,
        ) +
        '">'
      : "";
    return (
      illustration +
      '<div class="sectTitle ' +
      h.k +
      '">' +
      title +
      controls +
      (h.original
        ? '<small class="muted">题板原文　' + enc(h.original) + "</small>"
        : "") +
      "</div>" +
      (grid ? '<div class="capTab"><table>' + grid + "</table></div>" : "")
    );
  }
  function present(i, p, here, focusId) {
    const block = pages[i][p],
      g = db.deco[i][p] || {},
      cite = ["q", "poem", "qlist"].includes(g.tag);
    const heads = (g.heads || []).map(board).join("");
    let x = 0,
      body = "";
    const plain = Array.from(block.map((v) => v.body).join(""));
    const notes = new Map();
    for (const a of g.annotations || []) {
      if (!notes.has(a.at)) notes.set(a.at, []);
      notes.get(a.at).push(a);
    }
    const cuts = [...notes.keys()].sort((a, b) => a - b);
    for (const v of block) {
      const end = x + Array.from(v.body).length;
      if (end === x) continue;
      for (const stop of [...cuts.filter((c) => c > x && c < end), end]) {
        const str = formatted(plain, g.spans, x, stop);
        body +=
          '<a class="part' +
          (here.has(v.id) ? " current" : "") +
          '" data-visit="' +
          v.id +
          '" href="#' +
          v.id +
          '" title="' +
          v.id +
          "　" +
          tc(v.t) +
          '">' +
          str +
          "</a>";
        x = stop;
        for (const n of notes.get(x) || []) {
          const label = "（编者注：" + enc(n.note) + "）";
          body += n.id
            ? '<a class="aside' +
              (focusId === n.id ? " picked" : "") +
              (cite ? " separate" : "") +
              '" href="#' +
              n.id +
              '" data-visit="' +
              n.id +
              '" title="查看注释依据">' +
              label +
              "</a>"
            : '<span class="aside">' + label + "</span>";
        }
      }
    }
    return (
      heads +
      '<p class="paragraph' +
      (cite ? " cite" : "") +
      '"><span class="paraId">¶ ' +
      p +
      (cite ? " · 引文" : "") +
      "</span>" +
      (["list", "qlist"].includes(g.tag) ? enc(g.bullet || "•") + " " : "") +
      body +
      "</p>" +
      (g.after || []).map(board).join("")
    );
  }
  function showText(z, cards) {
    const here = new Set(cards.map((x) => x.id));
    if (st.mode === "L" && clean(st.query)) {
      const m = catalog[z.i],
        key = clean(st.query),
        j = m.full.indexOf(key, z.begin);
      if (j >= z.begin && j < z.stop) {
        const a = m.lines.indexOf(z);
        for (
          let k = a + 1;
          k < m.lines.length && m.lines[k].begin < j + key.length;
          k++
        ) {
          here.add(m.lines[k].id);
        }
      }
    }
    const ps = [
      ...new Set(
        [...here].flatMap((id) => {
          const r = rows.get(id);
          return r.parts ? r.parts.map((a) => a[0]) : [r.p];
        }),
      ),
    ].sort((a, b) => a - b);
    const body = ps.map((p) => present(z.i, p, here, z.id)).join("");
    $("context").innerHTML = body
      ? section(
          "成稿原段",
          "第 " +
            (ps.length < 3 ? ps.join("、") : ps[0] + "–" + ps.at(-1)) +
            " 段",
          '<span class="tiny">点击文字定位字幕</span>',
        ) +
        '<section class="box">' +
        body +
        "</section>"
      : '<p class="tipp" style="margin-top:15px">职员表期间的现场声已单独记录，未接入成稿。</p>';
    let links = "";
    const parallels = new Set(cards.flatMap((v) => v.refs));
    for (const mode of ["D", "N", "R"]) {
      const list = [...parallels]
        .filter((id) => id[0] === mode && id !== z.id)
        .map((id) => rows.get(id));
      if (!list.length) continue;
      links +=
        section(
          "关联" + modes[mode],
          list.length + (mode === "R" ? " 组" : " 条"),
        ) +
        '<div class="linkrow">' +
        list
          .map((v) => {
            const txt =
              mode === "N"
                ? trimTo(v.note, 58)
                : mode === "D"
                  ? trimTo(v.s) + " → " + trimTo(v.a)
                  : trimTo(v.old || "∅") + " → " + trimTo(v.new || "∅");
            return (
              '<a href="#' +
              v.id +
              '" data-visit="' +
              v.id +
              '" class="refbtn">' +
              label(v) +
              '<span class="mono">' +
              v.id +
              "</span><span>" +
              enc(txt) +
              "</span></a>"
            );
          })
          .join("") +
        "</div>";
    }
    $("related").innerHTML = links;
  }
  function bounds(z) {
    if (legacy && !legacy.targets.length) return [legacy.t, legacy.end];
    return (
      z.range || [
        Math.max(0, z.t - 0.85),
        Math.min(catalog[z.i].seconds, z.end + 1),
      ]
    );
  }
  const videoPath = (i) => file(catalog[i].movie);
  function render(z) {
    const m = catalog[z.i],
      cards = lookup(z),
      [a, b] = bounds(z);
    $("title").textContent = epn(z.i) + "　" + m.short;
    $("title").title = m.movie;
    $("meta").innerHTML =
      '<span class="mono">' +
      z.id +
      '</span><span class="divider"></span><time>' +
      length(z.t, z.end) +
      "</time>" +
      label(z) +
      (st.mode === "D" && z.ins ? "" : supl(z));
    $("finalLink").href = file(m.name);
    $("copy").textContent = "复制链接";
    $("bounds").innerHTML = "回放　<time>" + length(a, b) + "</time>";
    $("openVideo").href = videoPath(z.i) + "#t=" + a.toFixed(3);
    compare(z, m, cards);
    showPics(z, cards);
    showText(z, cards);
    checkPictures(z);
    extras(z, cards);
    $("footer").innerHTML =
      enc(m.movie) +
      "<br>全长 " +
      tc(m.seconds) +
      "　·　成稿 " +
      m.paras +
      " 段　·　" +
      nfmt(m.chars) +
      " 字（略标点）　·　" +
      outLink(file(m.name), "成稿", "") +
      (m.draft === false ? "" : "　" + outLink(file(m.draft), "草稿", "")) +
      "　" +
      outLink("对照/逐句对照/" + epn(z.i) + ".tsv", "本篇对照表", "");
  }
  const player = $("video");
  let stopAt = null,
    runToken = 0,
    lastSrc = null;
  function hideVideo(release = false) {
    stopAt = null;
    runToken++;
    player.pause();
    $("stage").hidden = true;
    $("closeVideo").hidden = true;
    $("problem").hidden = true;
    $("verb").textContent = "回放这一处";
    if (release && lastSrc !== null && (!current || lastSrc !== current.i)) {
      lastSrc = null;
      player.removeAttribute("src");
      player.load();
    }
  }
  function explain(msg) {
    $("problem").hidden = false;
    $("problem").innerHTML =
      enc(msg) +
      " 可点击“原片”或手动打开视频目录中的文件，跳到 " +
      tc(current.t) +
      "。";
  }
  async function replay(segment) {
    if (!current || catalog[current.i].changed) return;
    const z = current,
      [a, b] = Array.isArray(segment) ? segment : bounds(z),
      token = ++runToken;
    $("bounds").innerHTML = "回放　<time>" + length(a, b) + "</time>";
    player.pause();
    stopAt = null;
    $("stage").hidden = false;
    $("problem").hidden = true;
    $("closeVideo").hidden = false;
    if (lastSrc !== z.i || player.error) {
      lastSrc = z.i;
      player.src = videoPath(z.i);
      player.load();
    }
    try {
      player.playbackRate = Number($("rate").value);
      player.currentTime = a;
      stopAt = { a, b };
      await player.play();
      if (runToken !== token) return;
      $("verb").textContent = "从头再听";
      if ($("stage").getBoundingClientRect().bottom > window.innerHeight)
        $("stage").scrollIntoView({ block: "end" });
    } catch (e) {
      if (runToken !== token || e.name === "AbortError") return;
      explain(
        e.name === "NotAllowedError"
          ? "浏览器需要手动点击播放。"
          : "未能播放，请检查本地路径和浏览器的视频支持。",
      );
    }
  }
  player.addEventListener("seeking", () => {
    if (stopAt && Math.abs(player.currentTime - stopAt.a) > 0.12) stopAt = null;
  });
  function checkTime() {
    if (stopAt && !player.seeking && player.currentTime >= stopAt.b - 0.012) {
      stopAt = null;
      player.pause();
    }
  }
  player.addEventListener("timeupdate", checkTime);
  player.addEventListener("play", () => {
    const id = ++pass;
    const run = () => {
      if (pass === id && !player.paused && !player.ended) {
        checkTime();
        requestAnimationFrame(run);
      }
    };
    requestAnimationFrame(run);
  });
  player.addEventListener("error", () => {
    if (!$("stage").hidden && lastSrc)
      explain("未能加载原片，请检查相对位置和视频格式。");
  });
  $("rate").onchange = () => {
    player.playbackRate = Number($("rate").value);
  };
  $("listen").onclick = replay;
  $("closeVideo").onclick = () => hideVideo(false);

  function jumpTime(str) {
    let v = str
      .trim()
      .normalize("NFKC")
      .replace(/秒$/, "")
      .replace(/[时分]/g, ":")
      .replace(/\s+/g, "");
    if (!/^\d+(:\d+){0,2}(\.\d+)?$/.test(v)) return null;
    const parts = v.split(":").map(Number);
    if (parts.slice(1).some((f) => f >= 60)) return null;
    return parts.reduce((a, b) => a * 60 + b, 0);
  }
  function near(i, t) {
    const all = catalog[i].lines;
    let best = all[0],
      d = Infinity;
    for (const v of all) {
      if (t >= v.t && t < v.end) return v.id;
      let u = Math.min(Math.abs(t - v.end), Math.abs(v.t - t));
      if (u < d) {
        best = v;
        d = u;
      }
    }
    return best?.id;
  }
  function openJump() {
    $("goEp").value = st.ep || current?.i || 1;
    $("goTime").value = current ? tc(current.t) : "";
    $("status").textContent = "";
    $("jumper").showModal();
    $("goTime").focus();
    $("goTime").select();
  }
  $("jumpForm").onsubmit = (e) => {
    e.preventDefault();
    const q = $("goTime").value.trim().replace(/^#/, "").toUpperCase(),
      i = Number($("goEp").value);
    if (rows.has(q) || supplementary.has(q) || Object.hasOwn(db.history, q)) {
      $("jumper").close();
      visit(q);
      return;
    }
    if (!catalog[i]?.lines.length) {
      $("status").textContent = "本篇等待校对";
      return;
    }
    const v = jumpTime(q);
    if (v === null || v > catalog[i].seconds + 0.005) {
      $("status").textContent =
        "请输入完整编号，或 00:00 至 " +
        tc(catalog[i].seconds) +
        " 之间的时间。";
      return;
    }
    $("jumper").close();
    visit(near(i, v));
  };
  $("jumpBtn").onclick = openJump;
  $("guideBtn").onclick = () => $("guide").showModal();
  $("large").onclick = () => {
    $("large").classList.toggle("full");
  };
  $("tabs").onclick = (e) => {
    const el = e.target.closest("[data-mode]");
    if (!el) return;
    const mode = el.dataset.mode;
    if (mode === st.mode) {
      if (media.matches) listShow(true);
      return;
    }
    const spot = current;
    let id = "";
    if (spot && st.ep) {
      const cards = lookup(spot);
      id =
        mode === "L"
          ? cards[0]?.id
          : cards.flatMap((v) => v.refs).find((k) => k[0] === mode);
    }
    back = [];
    setState({ mode, ep: st.ep, query: st.query }, id);
    listShow(media.matches);
  };
  $("chips").onclick = (e) => {
    const el = e.target.closest("[data-filter]");
    if (el) mod({ filter: el.dataset.filter });
  };
  $("category").onchange = () => mod({ kind: $("category").value });
  $("episode").onchange = () => {
    const ep = Number($("episode").value);
    const keep = !ep || db[st.mode].some((z) => z.i === ep);
    mod(keep ? { ep } : { ep, mode: "L", kind: "", filter: "" });
  };
  function query() {
    clearTimeout(delay);
    const s = $("query").value;
    const k = s.trim().toUpperCase().replace(/^#/, "");
    if (supplementary.has(k) || Object.hasOwn(db.history, k)) {
      visit(k);
      return;
    }
    if (rows.has(k)) {
      if (
        st.mode !== k[0] ||
        (st.ep && st.ep !== rows.get(k).i) ||
        st.filter ||
        st.kind
      )
        visit(k);
      else if (st.query !== s) mod({ query: s });
      return;
    }
    if (st.query !== s) mod({ query: s });
  }
  $("query").addEventListener("input", (e) => {
    clearTimeout(delay);
    if (!e.isComposing) delay = setTimeout(query, 140);
  });
  $("query").addEventListener("compositionend", () => {
    clearTimeout(delay);
    delay = setTimeout(query, 140);
  });
  $("query").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      query();
      if (current) {
        listShow(false);
        $("query").blur();
      }
    }
  });
  $("resetBtn").onclick = reset;
  $("clearBtn").onclick = reset;
  $("toggleList").onclick = () => {
    listShow(true);
    draw(false);
  };
  $("hideList").onclick = () => listShow(false);
  $("prev").onclick = () => select(st.at - 1);
  $("next").onclick = () => select(st.at + 1);
  $("pageBack").onclick = () =>
    select(pageSize * (Math.floor(st.at / pageSize) - 1));
  $("pageNext").onclick = () =>
    select(pageSize * (Math.floor(st.at / pageSize) + 1));
  $("historyBtn").onclick = previousList;
  $("list").onclick = (e) => {
    const b = e.target.closest("[data-num]");
    if (b) {
      select(Number(b.dataset.num));
      listShow(false);
    }
  };
  $("copy").onclick = async () => {
    if (!current) return;
    const id = current.id;
    let done = false;
    try {
      await navigator.clipboard.writeText(location.href);
      done = true;
    } catch {
      const a = document.createElement("textarea");
      a.value = location.href;
      document.body.appendChild(a);
      a.select();
      try {
        done = document.execCommand("copy");
      } catch {}
      a.remove();
    }
    if (current?.id !== id) return;
    $("copy").textContent = done ? "已复制" : "复制地址栏";
    setTimeout(() => {
      if (current?.id === id) $("copy").textContent = "复制链接";
    }, 1800);
  };
  document.addEventListener("click", (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    const a = e.target.closest("[data-visit]");
    if (a) {
      e.preventDefault();
      visit(a.dataset.visit);
      return;
    }
    const b = e.target.closest("[data-zoom]");
    if (b) {
      $("large").classList.remove("full");
      $("large").src = b.dataset.zoom;
      $("raw").href = b.dataset.zoom;
      $("picLabel").textContent = b.dataset.label;
      $("zoom").showModal();
      $("zoom").scrollTop = 0;
      $("zoom").scrollLeft = 0;
      return;
    }
    const close = e.target.closest("[data-close]");
    if (close) $(close.dataset.close).close();
    if (e.target.tagName === "DIALOG") {
      const r = e.target.getBoundingClientRect();
      if (
        e.clientX < r.left ||
        e.clientX > r.right ||
        e.clientY < r.top ||
        e.clientY > r.bottom
      )
        e.target.close();
    }
  });
  document.addEventListener("keydown", (e) => {
    if (
      e.isComposing ||
      e.ctrlKey ||
      e.metaKey ||
      e.altKey ||
      document.querySelector("dialog[open]")
    )
      return;
    if (e.key === "Escape" && document.body.classList.contains("showList")) {
      listShow(false);
      return;
    }
    if (["INPUT", "SELECT", "TEXTAREA", "VIDEO"].includes(e.target.tagName))
      return;
    if (e.key === "/") {
      e.preventDefault();
      listShow(true);
      $("query").focus();
      $("query").select();
      return;
    }
    if (!current) return;
    if (e.target.isContentEditable) return;
    if (["ArrowLeft", "ArrowRight", "[", "]"].includes(e.key)) {
      e.preventDefault();
      const n = st.at + (["ArrowLeft", "["].includes(e.key) ? -1 : 1);
      if (n >= 0 && n < found.length) select(n);
    } else if (e.code === "Space" && !e.repeat) {
      if (e.target.matches("button:focus-visible:not(#listen)")) return;
      e.preventDefault();
      if (!player.paused) player.pause();
      else if (
        stopAt &&
        player.currentTime >= stopAt.a &&
        player.currentTime < stopAt.b
      )
        player.play().catch(() => replay());
      else replay();
    } else if (e.key === "Escape" && !$("stage").hidden) hideVideo();
  });

  function showMachine(z, cards) {
    const m = catalog[z.i];
    const first = Math.min(z.t, ...cards.map((x) => x.t)),
      last = Math.max(z.end, ...cards.map((x) => x.end));
    const voice = cards.every((c) => c.kind === "纯口播");
    const covers = new Set();
    const relevant = m.checks.filter((c) => {
      const overlaps = c.t < last && ((c.end ?? c.t) > first || c.t === first);
      const reasons = [];
      if (c.media.includes("画面")) {
        if (c.lines) {
          if (cards.some((r) => c.lines.includes(r.id)))
            reasons.push("字幕核看");
        } else if (c.frames?.length) {
          if (c.frames.some((t) => first <= t && t < last))
            reasons.push("场景核查");
        } else if (overlaps) {
          reasons.push(
            !m.check_version || c.legacy ? "历史画面时段" : "场景核查",
          );
        }
      }
      if (c.media.includes("原声") && overlaps) reasons.push("原声听校");
      for (const reason of reasons) covers.add(reason);
      return reasons.length > 0;
    });
    const events = [
      ...covers,
      cards.every((c) => c.calibrated)
        ? "已校准定位"
        : cards.some((c) => c.calibrated)
          ? "部分已校准"
          : "沿用自动定位",
    ].filter(Boolean);
    if (m.changed || cards.some((c) => "prior" in c))
      events.unshift("上次确认时");
    const scope =
      '<div class="coverage"><div><b>本篇</b>　' +
      enc(m.method) +
      "</div><div><b>本条</b>　" +
      events.join("、") +
      "</div>" +
      relevant
        .map(
          (c) =>
            "<div>" +
            (c.round && c.round === m.round && !c.legacy ? "确认轮" : "历史检查") +
            (c.owner ? " · " + enc(c.owner) : "") +
            "　" +
            enc(c.kind) +
            "　" +
            length(c.t, c.end ?? c.t) +
            "　" +
            enc(c.result) +
            "</div>",
        )
        .join("") +
      "</div>";
    function grid(raw) {
      const fields = [];
      for (const [key, [origin, all]] of Object.entries(raw)) {
        if (voice && key === "screen" && !all.length) continue;
        const title =
          (key === "audio" ? "音频稿" : "画面稿") + " · " + enc(origin);
        const hits = all.filter(([a, b]) => b > first && a < last);
        fields.push(
          "<div><h4>" +
            title +
            "</h4>" +
            (hits.length
              ? hits
                  .map(
                    ([a, b, txt, score, at, original]) =>
                      "<time>" +
                      length(a, b) +
                      (original ? "　原终点 " + tc(original) : "") +
                      (score != null
                        ? "　置信度 " + Number(score).toFixed(3)
                        : "") +
                      (at != null ? "　取帧 " + tc(at) : "") +
                      "</time><p>" +
                      enc(txt) +
                      "</p>",
                  )
                  .join("")
              : '<span class="muted">本段暂无识别文字</span>') +
            "</div>",
        );
      }
      return (
        '<div class="rawgrid' +
        (fields.length === 1 ? " only" : "") +
        '">' +
        fields.join("") +
        "</div>"
      );
    }
    const interval = ([a, b]) => b > first && a < last;
    const changes = Object.entries(m.latest).flatMap(([key, [, all]]) => {
      const before = m.machine[key][1].filter(interval),
        after = all.filter(interval);
      const excerpt = (items) => items.map((r) => r[2]).join(" / ");
      if (excerpt(before) !== excerpt(after))
        return [
          enc(excerpt(before) || "∅") + " → " + enc(excerpt(after) || "∅"),
        ];
      if (JSON.stringify(before) !== JSON.stringify(after))
        return ["时间或识别参数有更新"];
      return [];
    });
    const recent = Object.keys(m.latest).length
      ? "<h4>最新识别</h4>" +
        (changes.join("<br>") || "本段识别相同") +
        grid(m.latest)
      : "";
    $("machine").innerHTML =
      '<details class="raw" ' +
      (rawOpen ? "open" : "") +
      "><summary>查看原始识别 <small>" +
      (voice ? "按时间查看音频稿" : "按时间对照画面稿和音频稿") +
      "</small></summary>" +
      scope +
      grid(m.machine) +
      recent +
      "</details>";
    const raw = $("machine").firstChild;
    raw.ontoggle = () => {
      if (raw.isConnected) rawOpen = raw.open;
    };
  }

  function extras(z, cards) {
    const m = catalog[z.i],
      gone = legacy && !legacy.targets.length;
    $("modeTitle").textContent = modes[st.mode];
    const notices = m.notices.map(enc);
    if (legacy) {
      const targets = legacy.targets;
      notices.unshift(
        "<b>" +
          enc(legacy.id) +
          "</b>　" +
          (!targets.length
            ? "这条旧记录已删除。仍可回放原片或查看相邻字幕。"
            : targets.length > 1
              ? "记录已拆分，可逐条查看。"
              : "记录已合并。") +
          targets.map((id) => loc(id, id)).join(""),
      );
    }
    if (m.changed) notices.push("原片已更换。旧定位仅供参考，请重新确认。");
    else if (z.pending || cards.some((x) => "prior" in x)) {
      notices.push("当前显示最新成稿，上次确认的文字和检查依据保留供复核。");
      $("meta").insertAdjacentHTML(
        "beforeend",
        '<span class="tag pending">待复核</span>',
      );
    } else if (m.state !== "已校对") notices.push("本篇" + enc(m.state));
    if (cards.some((x) => x.coarse)) notices.push("本段仅有粗略时间。");
    $("caseNote").innerHTML = notices.join("<br>");
    for (const id of [
      "sideFacts",
      "context",
      "related",
      "bits",
      "machine",
      "pictures",
    ])
      $(id).hidden = !!gone;
    $("pictures").hidden = gone || !cards.some((c) => c.pictures.length);
    $("removed").hidden = !gone;
    document.querySelector(".playerbar").hidden = m.changed;
    if (gone) {
      $("removed").innerHTML =
        '<div class="noticeBody">原片位置　' +
        length(legacy.t, legacy.end) +
        "　" +
        loc(z.id, "查看此处现有字幕") +
        "</div>";
      $("meta").innerHTML =
        '<span class="tag">旧记录已失效</span> <time>' +
        length(legacy.t, legacy.end) +
        "</time>";
    }
    const bits = [
      ...new Map(
        cards.flatMap((v) => v.supp || []).map((b) => [b[3], b]),
      ).values(),
    ];
    $("bits").innerHTML =
      bits.length && !m.changed
        ? '<span class="muted">补录回听</span>' +
          bits
            .map(
              ([txt, a, b], i) =>
                '<button data-bit="' +
                i +
                '">▶ ' +
                enc(txt) +
                "　<time>" +
                length(a, b) +
                "</time></button>",
            )
            .join("")
        : "";
    $("bits").onclick = (e) => {
      const button = e.target.closest("[data-bit]");
      if (!button) return;
      const [, a, b] = bits[Number(button.dataset.bit)];
      const segment = [Math.max(0, a - 0.32), Math.min(m.seconds, b + 0.32)];
      replay(segment);
      $("bounds").innerHTML =
        "补录前后各留 0.32 秒　<time>" + length(...segment) + "</time>";
    };
    showMachine(z, cards);
  }
  function openHash() {
    const id = location.hash.slice(1).toUpperCase();
    if (
      id !== current?.id &&
      (rows.has(id) || supplementary.has(id) || Object.hasOwn(db.history, id))
    ) {
      visit(id, false);
    } else if (!current) setState({ mode: firstMode });
  }
  window.addEventListener("hashchange", openHash);
  openHash();
})();
