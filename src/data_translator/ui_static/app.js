(() => {
  const cfg = window.__DT_CONFIG__ || { token: "", defaultProfile: "" };
  const headers = { "X-UI-Token": cfg.token, "Content-Type": "application/json" };
  const byId = (id) => document.getElementById(id);

  let overviewData = null;
  let lastInboxSig = "";
  let lastAssetsSig = "";
  let activeSlot = "intake";
  let playgroundOpen = false;
  let dryrunOutputView = "json"; // "json" | "table"
  let lastDryrunOutputs = null;

  function toast(msg, kind = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    byId("toast-host").appendChild(el);
    setTimeout(() => el.remove(), 3600);
  }

  async function api(path, payload) {
    const opts = { headers };
    if (payload !== undefined) {
      opts.method = "POST";
      opts.body = JSON.stringify(payload);
    }
    const resp = await fetch("/api/" + path, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
    return data;
  }

  // ---- Embedded xterm.js Terminals ----
  const TERM_THEME = {
    background: "#090d14",
    foreground: "#e2e8f0",
    cursor: "#2dd4bf",
    selectionBackground: "rgba(45, 212, 191, 0.25)",
    black: "#0f172a",
    red: "#f43f5e",
    green: "#10b981",
    yellow: "#f59e0b",
    blue: "#38bdf8",
    magenta: "#c084fc",
    cyan: "#2dd4bf",
    white: "#e2e8f0",
  };

  const terminals = {};

  function initTerminal(slot) {
    const TerminalCtor = window.Terminal;
    const FitAddonCtor = window.FitAddon?.FitAddon || window.FitAddon;
    const term = new TerminalCtor({
      theme: TERM_THEME,
      fontFamily: '"Cascadia Code", "JetBrains Mono", Consolas, monospace',
      fontSize: 13,
      lineHeight: 1.28,
      cursorBlink: true,
      scrollback: 5000,
      convertEol: false,
    });
    const fitAddon = new FitAddonCtor();
    term.loadAddon(fitAddon);
    term.open(byId(`xterm-${slot}`));
    term.writeln(`\x1b[90m● ${slot === "intake" ? "整理" : "转换"} Agent 终端就绪。在左侧点击触发按钮即可启动实时会话。\x1b[0m`);

    const entry = { term, fitAddon, ws: null, slot };
    terminals[slot] = entry;

    term.onData((data) => {
      if (entry.ws && entry.ws.readyState === WebSocket.OPEN) {
        entry.ws.send(data);
      }
    });

    connectTerminalWS(slot);
  }

  function connectTerminalWS(slot) {
    const entry = terminals[slot];
    if (!entry) return;
    if (entry.ws && entry.ws.readyState <= 1) entry.ws.close();

    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/terminal/${slot}?token=${encodeURIComponent(cfg.token)}`);
    entry.ws = ws;

    ws.onopen = () => {
      fitSlot(slot);
    };
    ws.onmessage = (event) => {
      entry.term.write(event.data);
    };
    ws.onclose = () => {
      setTimeout(() => {
        if (terminals[slot]?.ws === ws) connectTerminalWS(slot);
      }, 2000);
    };
  }

  function fitSlot(slot) {
    const entry = terminals[slot];
    if (!entry) return;
    const mount = byId(`xterm-${slot}`);
    if (!mount || mount.offsetParent === null) return;
    try {
      entry.fitAddon.fit();
      const cols = entry.term.cols || 120;
      const rows = entry.term.rows || 34;
      if (entry.ws && entry.ws.readyState === WebSocket.OPEN) {
        entry.ws.send(JSON.stringify({ type: "resize", cols, rows }));
      }
    } catch {
      // ignore layout race
    }
  }

  function fitVisibleTerminals() {
    requestAnimationFrame(() => {
      fitSlot("intake");
      fitSlot("conversion");
    });
  }

  window.addEventListener("resize", fitVisibleTerminals);

  function selectTerminalSlot(slot) {
    activeSlot = slot;
    const isPlayground = slot === "playground";
    playgroundOpen = isPlayground;
    byId("terminal-grid").hidden = isPlayground;
    byId("playground-view").hidden = !isPlayground;
    document.querySelectorAll(".term-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.slot === slot);
    });
    if (!isPlayground) {
      document.querySelectorAll(".term-pane").forEach((pane) => {
        pane.classList.toggle("active", pane.dataset.slot === slot);
      });
      fitVisibleTerminals();
    }
  }

  function setPlaygroundMode(open, pairKey = null) {
    if (open) {
      selectTerminalSlot("playground");
      if (pairKey && byId("dryrun-converter")) {
        byId("dryrun-converter").value = pairKey;
        syncDryrunVersions();
      }
    } else {
      selectTerminalSlot(activeSlot === "playground" ? "intake" : activeSlot);
    }
  }

  function setStage(stage) {
    document.querySelectorAll(".stage-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.stage === stage);
    });
    document.querySelectorAll(".stage-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `panel-${stage}`);
    });
    if (stage === "inbox") selectTerminalSlot("intake");
    else if (stage === "convert") selectTerminalSlot("conversion");
    else if (stage === "assets") selectTerminalSlot("playground");
  }

  // ---- UI Rendering ----
  function esc(str) {
    return String(str ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function renderProfiles(profilesInfo) {
    const select = byId("profile-select");
    const prev = select.value || cfg.defaultProfile || profilesInfo.default_profile || "";
    select.innerHTML = "";
    const entries = Object.entries(profilesInfo.profiles || {});
    for (const [name, info] of entries) {
      const label = info.model ? `${name} (${info.model})` : `${name} (${info.provider})`;
      select.add(new Option(label, name));
    }
    if (entries.some(([n]) => n === prev)) select.value = prev;
  }

  function renderTerminalStatus(statusMap) {
    for (const slot of ["intake", "conversion"]) {
      const st = statusMap[slot] || {};
      const running = Boolean(st.running);
      const pill = byId(`pill-${slot}`);
      const name = slot === "intake" ? "整理 Agent" : "转换 Agent";
      pill.classList.toggle("running", running);
      pill.innerHTML = `<span class="dot"></span>${name}: ${running ? "运行中" : "空闲"}`;

      byId(`dot-${slot}`).classList.toggle("running", running);
      byId(`title-${slot}`).textContent = st.label || `${name} 终端`;
      byId(`meta-${slot}`).textContent = running
        ? `PID ${st.pid || "-"} · ${st.engine || ""} · ${st.profile || ""}`
        : st.exit_code !== null && st.exit_code !== undefined
          ? `已结束 (exit=${st.exit_code})`
          : "等待触发…";
    }
  }

  function renderInbox(pending, processed) {
    byId("badge-pending").textContent = String(pending.length);
    byId("processed-count").textContent = String(processed.length);

    const sig = JSON.stringify({ pending, processed });
    if (sig === lastInboxSig) return;
    lastInboxSig = sig;

    const openNotes = new Set(
      Array.from(document.querySelectorAll(".note-details[open]")).map((el) => el.dataset.noteKey)
    );

    const pendingEl = byId("pending-list");
    if (!pending.length) {
      pendingEl.innerHTML = `<div class="empty-state">inbox/pending/ 下暂无待整理批次。<br>在本地放好 <code>input/</code>、<code>output/</code>、<code>需求.md</code> 后点右上角「刷新」。</div>`;
    } else {
      pendingEl.innerHTML = pending.map((b) => {
        const inTip = b.input_files.join("\n") || "无文件";
        const outTip = b.output_files.join("\n") || "无文件";
        const isOpen = openNotes.has(b.name) ? " open" : "";
        const displayTitle = b.name === "pending" ? "inbox/pending/（直接投放区）" : b.name;
        return `
        <div class="card">
          <div class="card-top">
            <span class="card-title">${esc(displayTitle)}</span>
            ${b.has_pairs ? `<span class="tag ok" title="已提供成对输入/输出验证样例">配对样例 ${b.pairs_count} 条</span>` : ""}
          </div>
          <div class="tag-row">
            <span class="tag accent" title="input/ 目录下的文件：\n${esc(inTip)}">输入文件 ${b.input_files.length} 个</span>
            <span class="tag accent" title="output/ 目录下的文件：\n${esc(outTip)}">输出文件 ${b.output_files.length} 个</span>
            ${b.materials_files.length ? `<span class="tag">其他资料 ${b.materials_files.length} 个</span>` : ""}
          </div>
          ${b.requirements_preview ? `
            <details class="note-details" data-note-key="${esc(b.name)}"${isOpen}>
              <summary>查看 需求.md 摘要</summary>
              <pre>${esc(b.requirements_preview)}</pre>
            </details>` : ""}
          <div class="card-actions">
            <button class="btn btn-primary btn-sm" data-start-intake="${esc(b.name)}">开始整理 / 注册</button>
          </div>
        </div>
      `;
      }).join("");
    }

    const procEl = byId("processed-list");
    procEl.innerHTML = processed.length ? processed.map((b) => `
      <div class="card">
        <div class="card-top">
          <span class="card-title">${esc(b.name)}</span>
          <span class="tag ok">已归档</span>
        </div>
        ${b.conversion_pair ? `
          <div class="card-sub">${esc(b.conversion_pair.source)} → ${esc(b.conversion_pair.target)}</div>
          <div class="card-actions">
            <button class="btn btn-ghost btn-sm"
              data-jump-convert-source="${esc(b.conversion_pair.source)}"
              data-jump-convert-target="${esc(b.conversion_pair.target)}"
              data-jump-convert-rule="${esc(b.conversion_pair.rule || "default")}"
              data-jump-convert-pairs="${esc(b.pairs_path || "")}">去生成转换器</button>
          </div>` : ""}
      </div>
    `).join("") : `<div class="empty-state">暂无归档批次</div>`;

    // Suggested pairs in Stage 2
    const suggested = processed.filter((b) => b.conversion_pair);
    byId("suggested-pairs").innerHTML = suggested.length ? suggested.map((b) => `
      <div class="card">
        <div class="card-title">${esc(b.conversion_pair.source)} → ${esc(b.conversion_pair.target)}</div>
        <div class="card-sub">来自批次 ${esc(b.name)}${b.has_pairs ? ` · 含 ${b.pairs_count} 条配对样例` : ""}</div>
        <div class="card-actions">
          <button class="btn btn-ghost btn-sm"
            data-jump-convert-source="${esc(b.conversion_pair.source)}"
            data-jump-convert-target="${esc(b.conversion_pair.target)}"
            data-jump-convert-rule="${esc(b.conversion_pair.rule || "default")}"
            data-jump-convert-pairs="${esc(b.pairs_path || "")}">填入上方</button>
        </div>
      </div>
    `).join("") : `<div class="empty-state">完成入库后将在此显示推荐转换对</div>`;
  }

  function renderFormatsAndConverters(formats, converters) {
    byId("badge-formats").textContent = String(formats.length);
    byId("badge-converters").textContent = String(converters.length);

    const sig = JSON.stringify({ formats, converters });
    if (sig === lastAssetsSig) return;
    lastAssetsSig = sig;

    const fillSelect = (id, placeholder) => {
      const sel = byId(id);
      const cur = sel.value;
      sel.innerHTML = `<option value="">${placeholder}</option>`;
      for (const f of formats) sel.add(new Option(f.id, f.id));
      if (formats.some((f) => f.id === cur)) sel.value = cur;
    };
    fillSelect("conv-source", "选择输入格式");
    fillSelect("conv-target", "选择输出格式");

    // Dry-run selector
    const drSel = byId("dryrun-converter");
    const curDr = drSel.value;
    drSel.innerHTML = "";
    for (const c of converters) {
      drSel.add(new Option(`${c.source} → ${c.target} (v${c.active} · ${c.name})`, c.pair_key));
    }
    if (converters.some((c) => c.pair_key === curDr)) drSel.value = curDr;
    syncDryrunVersions();

    // Converter cards
    byId("converter-list").innerHTML = converters.length ? converters.map((c) => `
      <div class="card">
        <div class="card-top">
          <span class="card-title">${esc(c.name)}</span>
          <span class="tag ok">v${c.active}</span>
        </div>
        <div class="card-sub">${esc(c.source)} → ${esc(c.target)} (#${esc(c.rule)})</div>
        <div class="card-actions">
          <button class="btn btn-primary btn-sm" data-open-dryrun="${esc(c.pair_key)}">试跑测试</button>
          <button class="btn-xs" data-view-converter="${esc(c.name)}" data-version="${c.active}">查看源码</button>
          ${c.versions.length > 1 ? c.versions.map((v) =>
            v === c.active ? "" : `<button class="btn-xs" data-activate-pair="${esc(c.pair_key)}" data-version="${v}">切到 v${v}</button>`
          ).join("") : ""}
        </div>
      </div>
    `).join("") : `<div class="empty-state">暂无已发布转换器</div>`;

    // Format cards
    byId("format-list").innerHTML = formats.length ? formats.map((f) => `
      <div class="card">
        <div class="card-top">
          <span class="card-title">${esc(f.id)}</span>
          ${f.has_verified_fetch ? `<span class="tag ok">已验证取数</span>` : `<span class="tag">静态样例</span>`}
        </div>
        <div class="card-sub">${esc(f.description || "无描述")} · ${f.field_count} 个字段</div>
        <div class="card-actions">
          <button class="btn-xs" data-view-format="${esc(f.id)}">查看 Schema 与样例</button>
        </div>
      </div>
    `).join("") : `<div class="empty-state">暂无已登记格式</div>`;
  }

  async function refreshOverview(silent = false) {
    try {
      const data = await api("overview");
      overviewData = data;
      byId("root-path").textContent = data.root;
      renderProfiles(data.profiles);
      renderTerminalStatus(data.terminals);
      renderInbox(data.pending_batches, data.processed_batches);
      renderFormatsAndConverters(data.formats, data.converters);
      if (!silent) toast("已刷新本地目录与资产");
    } catch (err) {
      toast(err.message, "error");
    }
  }

  // ---- Modal Helpers ----
  function openModal(title, html) {
    byId("modal-title").textContent = title;
    byId("modal-body").innerHTML = html;
    byId("modal-backdrop").hidden = false;
  }
  byId("modal-close").addEventListener("click", () => { byId("modal-backdrop").hidden = true; });
  byId("modal-backdrop").addEventListener("click", (e) => {
    if (e.target === byId("modal-backdrop")) byId("modal-backdrop").hidden = true;
  });

  // ---- Event Wiring ----
  document.querySelectorAll(".stage-tab").forEach((btn) => {
    btn.addEventListener("click", () => setStage(btn.dataset.stage));
  });
  document.querySelectorAll(".term-tab").forEach((btn) => {
    btn.addEventListener("click", () => selectTerminalSlot(btn.dataset.slot));
  });

  function openFormatsModal() {
    const formats = overviewData?.formats || [];
    if (!formats.length) {
      openModal("已登记的数据格式（0）", `<div class="empty-state">格式库中尚无已登记格式，请先在「① 资料入库」整理入库。</div>`);
      return;
    }
    const cards = formats.map((f) => {
      const previewFields = (f.fields || []).slice(0, 12).map((k) => `<span class="tag">${esc(k)}</span>`).join("");
      const more = (f.fields || []).length > 12 ? `<span class="tag">+${f.fields.length - 12} 个字段</span>` : "";
      return `
        <div class="card">
          <div class="card-top">
            <span class="card-title">${esc(f.id)}</span>
            <div style="display:flex;gap:6px;align-items:center;">
              <span class="tag accent">${f.field_count} 字段</span>
              ${f.has_verified_fetch ? `<span class="tag ok">已验证取数</span>` : `<span class="tag">静态样例</span>`}
            </div>
          </div>
          <div class="card-sub">${esc(f.description || "无描述")}</div>
          <div class="tag-row">${previewFields}${more}</div>
          <div class="card-actions">
            <button class="btn-xs" data-view-format="${esc(f.id)}">查看完整 Schema 与样例</button>
          </div>
        </div>
      `;
    }).join("");
    openModal(`已登记的数据格式（共 ${formats.length} 种）`, `<div class="card-list">${cards}</div>`);
  }

  byId("formats-modal-btn").addEventListener("click", openFormatsModal);

  byId("refresh-btn").addEventListener("click", () => refreshOverview(false));

  byId("help-btn").addEventListener("click", () => {
    openModal("新手快速上手指南（三步跑通 Data Translator）", `
      <div style="display:flex;flex-direction:column;gap:14px;font-size:13px;line-height:1.65;">
        <div>
          <strong style="color:#2dd4bf;">整体定位：</strong>
          把不同数据源/回测系统之间的结构差异，通过 AI 沉淀为<strong>可复用、可验证、零 AI 固定运行</strong>的本地 Python 转换器。
        </div>
        <div>
          <strong>第 1 步 · 资料入库（① 资料入库）</strong><br>
          1. 直接在 <code>inbox/pending/</code> 下放好 <code>input/</code>（输入样例与取数脚本）、<code>output/</code>（输出样例与取数脚本）和 <code>需求.md</code>（可选放 <code>pairs.json</code>）；<br>
          2. 点右上角<strong>「刷新」</strong> → 点批次卡片上的<strong>「开始整理 / 注册」</strong>；<br>
          3. 右侧终端会实时启动原生 Codex CLI（或 DeepSeek）做查重、提取 Schema 与实测取数；需要确认时直接点击终端区域键入回复即可。
        </div>
        <div>
          <strong>第 2 步 · 生成转换器（② 转换生成）</strong><br>
          1. 切到左侧「② 转换生成」，选择已登记的输入/输出格式（或直接点「快捷推荐对」一键填入）；<br>
          2. 点<strong>「启动转换 Agent」</strong>，右侧终端按三步确认流程（字段含义 → 映射与默认值 → 完整方案）与你对齐后再写代码、跑冒烟试转和稳定性检验；<br>
          3. 验收通过后确认发布（勾选 <code>--auto-publish</code> 可在验收通过后自动落盘）。
        </div>
        <div>
          <strong>第 3 步 · 资产查看与生产试跑（③ 资产与试跑）</strong><br>
          1. 切到「③ 资产与试跑」，右侧会自动切到<strong>「③ 试跑测试台」</strong>，可随时与两个 Agent 终端标签页自由切换；<br>
          2. 选中转换器后点「填入格式样例」→「试跑转换」，走纯本地 <code>runtime.translate()</code> 零 AI 实时验证结果。
        </div>
        <div>
          <strong>小技巧：</strong>
          点击顶部<strong>「已有格式」</strong>可随时弹窗查看全部已登记格式与完整 Schema；顶部<strong>「模型」</strong>下拉框可随时切换 <code>ppchat (gpt-6.1-sol)</code> / <code>deepseek</code> / <code>codex</code>。
        </div>
      </div>
    `);
  });

  // Delegate clicks in sidebar
  document.addEventListener("click", async (e) => {
    const startIntake = e.target.closest("[data-start-intake]");
    if (startIntake) {
      const batch = startIntake.dataset.startIntake;
      selectTerminalSlot("intake");
      fitSlot("intake");
      const term = terminals.intake?.term;
      try {
        await api("session/intake/start", {
          batch,
          profile: byId("profile-select").value,
          engine: byId("engine-select").value,
          cols: term?.cols || 120,
          rows: term?.rows || 34,
        });
        toast(`已启动整理 Agent: ${batch}`);
        refreshOverview(true);
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }

    const jumpBtn = e.target.closest("[data-jump-convert-source]");
    if (jumpBtn) {
      setStage("convert");
      byId("conv-source").value = jumpBtn.dataset.jumpConvertSource;
      byId("conv-target").value = jumpBtn.dataset.jumpConvertTarget;
      byId("conv-rule").value = jumpBtn.dataset.jumpConvertRule || "default";
      byId("conv-evidence").value = jumpBtn.dataset.jumpConvertPairs || "";
      toast("已填入转换对参数，点击「启动转换 Agent」即可开始");
      return;
    }

    if (e.target.closest("[data-open-formats-list]")) {
      openFormatsModal();
      return;
    }

    const viewFmt = e.target.closest("[data-view-format]");
    if (viewFmt) {
      try {
        const detail = await api("format/" + encodeURIComponent(viewFmt.dataset.viewFormat));
        const fields = Object.entries(detail.schema?.fields || {});
        const rows = fields.map(([k, v]) => `
          <tr>
            <td><code>${esc(k)}</code></td>
            <td><code>${esc((v.types || []).join(" | "))}</code></td>
            <td>${v.nullable ? "可空" : "非空"}</td>
            <td>${v.required ? "必填" : "可选"}</td>
          </tr>
        `).join("");
        openModal(`格式详情 · ${detail.id}`, `
          <div style="margin-bottom:10px;">
            <button class="btn-xs" data-open-formats-list>← 返回已有格式列表</button>
          </div>
          <p class="card-sub">${esc(detail.description || "无描述")}</p>
          <table class="schema-table">
            <thead><tr><th>字段路径</th><th>类型</th><th>空值</th><th>出现</th></tr></thead>
            <tbody>${rows || "<tr><td colspan='4'>无结构化字段</td></tr>"}</tbody>
          </table>
          <h4>样例记录 (前 ${detail.samples.length} 条)</h4>
          <pre>${esc(JSON.stringify(detail.samples, null, 2))}</pre>
        `);
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }

    const openDryrun = e.target.closest("[data-open-dryrun]");
    if (openDryrun) {
      setPlaygroundMode(true, openDryrun.dataset.openDryrun);
      return;
    }

    const viewConv = e.target.closest("[data-view-converter]");
    if (viewConv) {
      try {
        const d = await api(`converter/${encodeURIComponent(viewConv.dataset.viewConverter)}/v${viewConv.dataset.version}`);
        openModal(`转换器 · ${d.name} (v${d.version})`, `
          <p class="card-sub">${esc(d.contract || "")}</p>
          <h4>字段映射</h4>
          <pre>${esc((d.mapping || []).join("\n"))}</pre>
          <h4 style="margin-top:12px">converter.py</h4>
          <pre>${esc(d.code)}</pre>
        `);
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }

    const actBtn = e.target.closest("[data-activate-pair]");
    if (actBtn && overviewData) {
      const target = overviewData.converters.find((c) => c.pair_key === actBtn.dataset.activatePair);
      if (!target) return;
      try {
        await api("converter/activate", {
          source: target.source, target: target.target, rule: target.rule, version: Number(actBtn.dataset.version),
        });
        toast(`已切换 ${target.name} 生效版本为 v${actBtn.dataset.version}`);
        refreshOverview(true);
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }

    const termCmd = e.target.closest("[data-cmd]");
    if (termCmd) {
      const slot = termCmd.dataset.slot;
      const cmd = termCmd.dataset.cmd;
      if (cmd === "clear") {
        terminals[slot]?.term.clear();
        return;
      }
      try {
        await api(`session/${slot}/${cmd}`, {});
        refreshOverview(true);
      } catch (err) {
        toast(err.message, "error");
      }
      return;
    }
  });

  // Start conversion form
  byId("convert-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    selectTerminalSlot("conversion");
    fitSlot("conversion");
    const term = terminals.conversion?.term;
    try {
      await api("session/conversion/start", {
        source: byId("conv-source").value,
        target: byId("conv-target").value,
        rule: byId("conv-rule").value,
        evidence_file: byId("conv-evidence").value,
        update: byId("conv-update").checked,
        auto_publish: byId("conv-auto").checked,
        profile: byId("profile-select").value,
        engine: byId("engine-select").value,
        cols: term?.cols || 120,
        rows: term?.rows || 34,
      });
      toast("已启动转换 Agent");
      refreshOverview(true);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // ---- Dedicated Dry-Run Playground Logic ----
  function currentDryrunConverter() {
    if (!overviewData) return null;
    return overviewData.converters.find((c) => c.pair_key === byId("dryrun-converter").value) || null;
  }

  function syncDryrunVersions() {
    const conv = currentDryrunConverter();
    const verSel = byId("dryrun-version");
    if (!verSel) return;
    verSel.innerHTML = "";
    if (!conv) return;
    for (const v of conv.versions) {
      verSel.add(new Option(`v${v}${v === conv.active ? " (当前)" : ""}`, String(v)));
    }
    verSel.value = String(conv.active);
  }

  function updateDryrunInputStatus() {
    const badge = byId("dryrun-input-status");
    const raw = byId("dryrun-input").value.trim();
    if (!raw) {
      badge.textContent = "等待输入";
      badge.className = "pg-badge";
      return;
    }
    try {
      const parsed = JSON.parse(raw);
      const n = Array.isArray(parsed) ? parsed.length : 1;
      badge.textContent = `JSON 合法 · ${n} 条记录`;
      badge.className = "pg-badge";
    } catch {
      badge.textContent = "JSON 语法有误";
      badge.className = "pg-badge err";
    }
  }

  function renderDryrunOutputs() {
    const jsonEl = byId("dryrun-output-json");
    const tableEl = byId("dryrun-output-table");
    const placeholder = byId("dryrun-placeholder");
    if (lastDryrunOutputs === null) {
      placeholder.hidden = false;
      jsonEl.hidden = true;
      tableEl.hidden = true;
      return;
    }
    placeholder.hidden = true;
    jsonEl.classList.remove("error");
    jsonEl.textContent = JSON.stringify(lastDryrunOutputs, null, 2);

    if (dryrunOutputView === "json") {
      jsonEl.hidden = false;
      tableEl.hidden = true;
      return;
    }
    jsonEl.hidden = true;
    tableEl.hidden = false;
    if (!lastDryrunOutputs.length) {
      tableEl.innerHTML = `<div class="empty-state">输出为空（记录可能已被转换器过滤丢弃）</div>`;
      return;
    }
    tableEl.innerHTML = lastDryrunOutputs.map((rec, idx) => {
      const entries = rec && typeof rec === "object" ? Object.entries(rec) : [["value", rec]];
      const rows = entries.map(([k, v]) => {
        const display = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v);
        return `<tr><th>${esc(k)}</th><td>${esc(display)}</td></tr>`;
      }).join("");
      return `
        <div class="pg-record-card">
          <div class="pg-record-title">输出记录 #${idx + 1}（${entries.length} 个字段）</div>
          <table class="pg-kv-table"><tbody>${rows}</tbody></table>
        </div>
      `;
    }).join("");
  }

  byId("dryrun-converter").addEventListener("change", syncDryrunVersions);
  byId("dryrun-input").addEventListener("input", updateDryrunInputStatus);

  byId("dryrun-view-tabs").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-view]");
    if (!btn) return;
    dryrunOutputView = btn.dataset.view;
    document.querySelectorAll("#dryrun-view-tabs .seg-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.view === dryrunOutputView);
    });
    renderDryrunOutputs();
  });

  byId("dryrun-fill-sample").addEventListener("click", async () => {
    const conv = currentDryrunConverter();
    if (!conv) return toast("请先选择一个已发布转换器", "error");
    try {
      const detail = await api("format/" + encodeURIComponent(conv.source));
      if (!detail.samples?.length) return toast("该输入格式没有结构化样例", "error");
      byId("dryrun-input").value = JSON.stringify(detail.samples[0], null, 2);
      updateDryrunInputStatus();
      toast(`已填入 ${conv.source} 样例`);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  byId("dryrun-format-json").addEventListener("click", () => {
    try {
      const parsed = JSON.parse(byId("dryrun-input").value);
      byId("dryrun-input").value = JSON.stringify(parsed, null, 2);
      updateDryrunInputStatus();
    } catch {
      toast("当前内容不是合法 JSON，无法格式化", "error");
    }
  });

  byId("dryrun-view-code").addEventListener("click", async () => {
    const conv = currentDryrunConverter();
    if (!conv) return toast("请先选择一个已发布转换器", "error");
    const ver = Number(byId("dryrun-version").value) || conv.active;
    try {
      const d = await api(`converter/${encodeURIComponent(conv.name)}/v${ver}`);
      openModal(`转换器 · ${d.name} (v${d.version})`, `
        <p class="card-sub">${esc(d.contract || "")}</p>
        <h4>字段映射</h4>
        <pre>${esc((d.mapping || []).join("\n"))}</pre>
        <h4 style="margin-top:12px">converter.py</h4>
        <pre>${esc(d.code)}</pre>
      `);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  byId("dryrun-copy-btn").addEventListener("click", async () => {
    if (lastDryrunOutputs === null) return toast("暂无可复制的输出结果", "error");
    try {
      await navigator.clipboard.writeText(JSON.stringify(lastDryrunOutputs, null, 2));
      toast("已复制输出 JSON 到剪贴板");
    } catch {
      toast("复制失败，请手动选中复制", "error");
    }
  });

  byId("dryrun-run-btn").addEventListener("click", async () => {
    const conv = currentDryrunConverter();
    if (!conv) return toast("请先选择一个已发布转换器", "error");
    let records;
    try {
      records = JSON.parse(byId("dryrun-input").value);
    } catch {
      return toast("输入内容不是合法 JSON", "error");
    }
    const ver = Number(byId("dryrun-version").value) || conv.active;
    try {
      const res = await api("dry-run", {
        source: conv.source, target: conv.target, rule: conv.rule, version: ver, records,
      });
      lastDryrunOutputs = res.outputs;
      byId("dryrun-meta").textContent = `转换成功 · 输出 ${res.emitted_count} 条记录 · 耗时 ${res.elapsed_ms} ms (${conv.name} v${ver})`;
      renderDryrunOutputs();
      toast(`试跑成功（${res.elapsed_ms} ms）`);
    } catch (err) {
      lastDryrunOutputs = null;
      byId("dryrun-placeholder").hidden = true;
      byId("dryrun-output-table").hidden = true;
      const jsonEl = byId("dryrun-output-json");
      jsonEl.hidden = false;
      jsonEl.classList.add("error");
      jsonEl.textContent = `转换失败:\n${err.message}`;
      byId("dryrun-meta").textContent = "转换报错";
      toast(err.message, "error");
    }
  });

  // Boot
  initTerminal("intake");
  initTerminal("conversion");
  refreshOverview(true);
  setInterval(() => refreshOverview(true), 4000);
})();
