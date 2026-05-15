/* FlowMap — Heat graph + scenario panel */
"use strict";

// ── Node box dimensions ────────────────────────────────────────────────
const NODE_W = 164;
const NODE_H = 50;

// ── State ──────────────────────────────────────────────────────────────
const S = {
  endpoints: [],
  entities: [],
  activeEndpointId: null,
  activeTab: "endpoints",
  searchQuery: "",
  nodes: [],       // {id, className, methodName, type, complexity, expanded, hasChildren, x, y}
  links: [],       // {source, target, always}
  simulation: null,
  selectedNodeId: null,
  // Navigation aids:
  focusId: null,         // node currently in focus — drives breadcrumb + path highlight
  hoverFocusId: null,    // node currently hovered — overrides focus highlight while present
  rootEndpointNodeId: null,  // the controller-handler node for the active endpoint
  panelStack: [],  // [{className, methodName}]
  // Live debugger state
  liveActive: false,
  liveInterval: null,
  liveTraces: [],
  drawerHeight: 220,
  activeTraceId: null,
  // Trace graph mode
  traceMode: false,
  _overlayMode: false,       // true = static graph + trace overlay; false = raw trace tree
  _executedMethods: null,    // Map: "ClassName.methodName" -> span
  _savedNodes: [],
  _savedLinks: [],
  _savedEndpointId: null,
};

// ── Boot ───────────────────────────────────────────────────────────────
(async () => {
  initGraph();
  await Promise.all([loadStats(), loadEndpoints(), loadEntities()]);
  bindSearch();
  bindTabs();
  document.getElementById("panel-close").addEventListener("click", closePanel);
  document.getElementById("overlay-close").addEventListener("click", closeOverlay);
  document.getElementById("trace-back-btn").addEventListener("click", exitTraceMode);
  document.getElementById("node-drill-close").addEventListener("click", closeDrillModal);
  document.getElementById("node-drill-modal").addEventListener("click", e => {
    if (e.target === document.getElementById("node-drill-modal")) closeDrillModal();
  });
  document.getElementById("reset-graph-btn").addEventListener("click", resetGraph);
  document.getElementById("fit-graph-btn").addEventListener("click", () => fitGraphToView(700));
  initLiveDebugger();
  initFlameInteractions();
  // Re-render the flame chart on window resize so it stays sharp.
  window.addEventListener("resize", () => {
    if (S._activeTrace) renderFlameChart(S._activeTrace);
  });
  // One-shot poll at boot so the Live tab count is up to date even
  // before the user opens the tab.
  pollTraces();
})();

// ── Stats / lists ──────────────────────────────────────────────────────
async function loadStats() {
  try {
    const s = await api("/api/stats");
    document.getElementById("stats-bar").innerHTML = [
      badge(s.endpointCount, "endpoints"),
      badge(s.entityCount, "entities"),
      badge(s.serviceCount, "services"),
      s.multiUseFieldCount > 0 ? badge(s.multiUseFieldCount, "multi-use", true) : "",
    ].join("");
  } catch (_) {}
}
function badge(n, l, w) {
  return `<span class="stat-badge${w?" warn":""}"><span class="num">${n}</span> ${l}</span>`;
}
async function loadEndpoints() {
  S.endpoints = await api("/api/endpoints");
  renderEndpointList();
}
async function loadEntities() {
  S.entities = await api("/api/entities");
  renderEntityList();
}

// ── Endpoint list ──────────────────────────────────────────────────────
function renderEndpointList() {
  const q = S.searchQuery.toLowerCase();
  const filtered = S.endpoints.filter(ep =>
    !q || ep.path.toLowerCase().includes(q) ||
    ep.controllerClass.toLowerCase().includes(q) ||
    ep.httpMethod.toLowerCase().includes(q)
  );
  const groups = {};
  filtered.forEach(ep => (groups[ep.controllerClass] = groups[ep.controllerClass] || []).push(ep));

  const container = document.getElementById("endpoint-list");
  if (!filtered.length) { container.innerHTML = `<p class="list-empty">No endpoints match</p>`; return; }

  container.innerHTML = Object.entries(groups).map(([ctrl, eps]) => `
    <div class="ep-group">
      <div class="ep-group-header">${ctrl}</div>
      ${eps.map(ep => `
        <div class="ep-item ${ep.id === S.activeEndpointId ? "active" : ""}" data-epid="${escHtml(ep.id)}">
          <span class="method-badge method-${ep.httpMethod}">${ep.httpMethod}</span>
          <span class="ep-path" title="${escHtml(ep.path)}">${escHtml(ep.path)}</span>
        </div>`).join("")}
    </div>`).join("");

  container.querySelectorAll(".ep-item[data-epid]").forEach(el =>
    el.addEventListener("click", () => selectEndpoint(el.dataset.epid)));
}

// ── Entity list ────────────────────────────────────────────────────────
function renderEntityList() {
  const q = S.searchQuery.toLowerCase();
  const filtered = S.entities.filter(e => !q || e.name.toLowerCase().includes(q));
  const multi = filtered.filter(e => e.fields.some(f => f.multiUse));
  const normal = filtered.filter(e => !e.fields.some(f => f.multiUse));
  const renderItem = e => {
    const n = e.fields.filter(f => f.multiUse).length;
    return `<div class="entity-item" data-entity="${escHtml(e.name)}">
      <span class="entity-name">${escHtml(e.name)}</span>
      ${n > 0 ? `<span class="entity-badge">${n}</span>` : ""}
    </div>`;
  };
  let html = "";
  if (multi.length) { html += `<div class="ep-group-header">Multi-use fields</div>` + multi.map(renderItem).join(""); }
  if (normal.length) { if (multi.length) html += `<div class="ep-group-header" style="margin-top:8px">All entities</div>`; html += normal.map(renderItem).join(""); }
  const container = document.getElementById("entity-list");
  container.innerHTML = html || `<p class="list-empty">No entities found</p>`;
  container.querySelectorAll(".entity-item[data-entity]").forEach(el =>
    el.addEventListener("click", () => openEntityOverlay(el.dataset.entity)));
}

// ── Endpoint selection → seed graph ───────────────────────────────────
async function selectEndpoint(id) {
  S.activeEndpointId = id;
  S.panelStack = [];
  renderEndpointList();
  closePanel();

  const ep = S.endpoints.find(e => e.id === id);
  if (!ep) return;

  document.getElementById("graph-title").textContent = `${ep.httpMethod}  ${ep.path}`;
  document.getElementById("graph-placeholder").style.display = "none";

  S.nodes = [];
  S.links = [];

  const rootId = `${ep.controllerClass}.${ep.handlerMethod}`;
  const svgEl = document.getElementById("graph-svg");
  const cx = svgEl.clientWidth / 2;
  const cy = 100;

  // Single START pill above the root controller
  S.nodes.push({ id: "__GRAPH_START__", className: "", methodName: "START", type: "start",
    complexity: 0, expanded: true, hasChildren: false, x: cx, y: cy - 80 });

  S.nodes.push({
    id: rootId,
    className: ep.controllerClass,
    methodName: ep.handlerMethod,
    type: "controller",
    complexity: 1,
    expanded: false,
    hasChildren: true,
    x: cx, y: cy,
  });

  S.links.push({ source: "__GRAPH_START__", target: rootId, always: true, seq: false, label: "" });

  S.rootEndpointNodeId = rootId;
  S.focusId = rootId;
  S.hoverFocusId = null;

  restartSimulation();
  await expandNode(rootId);
  setFocus(rootId, {center: true});
}

// ── Graph init ─────────────────────────────────────────────────────────
function initGraph() {
  const svg = d3.select("#graph-svg");
  const g = svg.select("#graph-root");

  const zoom = d3.zoom().scaleExtent([0.1, 3]).on("zoom", e => g.attr("transform", e.transform));
  svg.call(zoom);
  S.zoom = zoom;

  // Lightweight simulation only used to resolve link objects (source/target refs).
  // Positions are computed deterministically by computeTreeLayout(), not physics.
  S.simulation = d3.forceSimulation()
    .force("link", d3.forceLink().id(d => d.id).strength(0))
    .alphaDecay(1)   // stop immediately — we don't want physics movement
    .on("tick", ticked);
}

function restartSimulation() {
  const g = d3.select("#graph-root");
  g.selectAll("*").remove();
  g.append("g").attr("class", "links-layer");
  g.append("g").attr("class", "labels-layer");
  g.append("g").attr("class", "nodes-layer");

  computeTreeLayout();
  S.simulation.nodes(S.nodes);
  S.simulation.force("link").links(S.links);
  S.simulation.alpha(0).restart();
  renderGraphElements();
}

// ── Deterministic tree layout ──────────────────────────────────────────
// Positions every node at a fixed x/y based on depth + subtree width.
// No physics — layout is stable and consistent.
const ROW_H  = 120;  // vertical gap between depth levels
const COL_W  = NODE_W + 50;  // minimum horizontal slot width

function computeTreeLayout() {
  if (!S.nodes.length) return;

  // Build adjacency from current links (use string ids before D3 resolves them).
  // A node may be a child of multiple parents (DAG). To keep the tree layout
  // sensible we pick a single "canonical" parent per node — the first link
  // that points at it. Other links are still drawn as crosslinks, but the
  // canonical parent is what positions the node and recursively its subtree.
  const childrenOf = new Map();
  const parentOf   = new Map();
  const allParents = new Map();   // for debugging / future "show all paths"

  S.links.forEach(l => {
    const src = l.source.id !== undefined ? l.source.id : l.source;
    const tgt = l.target.id !== undefined ? l.target.id : l.target;
    if (!childrenOf.has(src)) childrenOf.set(src, []);
    if (!childrenOf.get(src).includes(tgt)) childrenOf.get(src).push(tgt);
    if (!parentOf.has(tgt)) parentOf.set(tgt, src);
    if (!allParents.has(tgt)) allParents.set(tgt, new Set());
    allParents.get(tgt).add(src);
  });

  // Find root: a node that has no canonical parent. Prefer the START node.
  let root = S.nodes.find(n => n.id === "__GRAPH_START__");
  if (!root) root = S.nodes.find(n => !parentOf.has(n.id));
  if (!root) root = S.nodes[0];

  const svgEl = document.getElementById("graph-svg");
  const svgW  = svgEl.clientWidth || 900;
  const cx    = svgW / 2;

  // Only consider canonical children when measuring subtree width / laying out,
  // so a node that appears as someone else's grand-child doesn't inflate the
  // width of its own canonical parent.
  function canonicalKids(id) {
    return (childrenOf.get(id) || []).filter(k => parentOf.get(k) === id);
  }

  const widthCache = new Map();
  function subtreeW(id) {
    if (widthCache.has(id)) return widthCache.get(id);
    const kids = canonicalKids(id);
    const w = kids.length
      ? Math.max(COL_W, kids.reduce((s, k) => s + subtreeW(k), 0))
      : COL_W;
    widthCache.set(id, w);
    return w;
  }

  const positioned = new Set();   // safety net against cycles
  function assignPos(id, centerX, depth) {
    if (positioned.has(id)) return;
    positioned.add(id);

    const node = S.nodes.find(n => n.id === id);
    if (!node) return;
    node.x = centerX;
    node.y = depth * ROW_H + 60;

    const kids = canonicalKids(id);
    if (!kids.length) return;

    const totalW = kids.reduce((s, k) => s + subtreeW(k), 0);
    let xCursor = centerX - totalW / 2;
    kids.forEach(kid => {
      const w = subtreeW(kid);
      assignPos(kid, xCursor + w / 2, depth + 1);
      xCursor += w;
    });
  }

  widthCache.clear();
  assignPos(root.id, cx, 0);

  // Any orphaned nodes (no canonical parent because they got attached to a
  // node that's no longer in the graph) get placed off to one side so they
  // don't render at (0,0) on top of the root.
  let orphanX = 40;
  S.nodes.forEach(n => {
    if (!positioned.has(n.id)) {
      n.x = orphanX;
      n.y = 40;
      orphanX += COL_W;
    }
  });
}

function renderGraphElements() {
  const g = d3.select("#graph-root");

  // ── Links ──────────────────────────────────────────────────────────
  g.select(".links-layer")
    .selectAll("line.link")
    .data(S.links, d => `${d.source.id||d.source}-${d.target.id||d.target}`)
    .join(
      enter => enter.append("line")
        .attr("class", d => _linkClass(d))
        .attr("stroke-dasharray", d => (!d.seq && !d.always) ? "5,4" : null)
        .attr("marker-end", d => _linkMarker(d)),
      update => update
        .attr("class", d => _linkClass(d))
        .attr("marker-end", d => _linkMarker(d)),
      exit => exit.remove()
    );

  // ── Edge labels ────────────────────────────────────────────────────
  const labelData = S.links.filter(l => l.label || l._liveLabel);
  g.select(".labels-layer")
    .selectAll("text.link-label")
    .data(labelData, d => `lbl-${d.source.id||d.source}-${d.target.id||d.target}`)
    .join(
      enter => enter.append("text")
        .attr("class", d => _isLinkExecuted(d) ? "link-label executed" : "link-label")
        .attr("text-anchor", "middle")
        .attr("font-size", 9)
        .attr("pointer-events", "none")
        .text(d => d._liveLabel || d.label),
      update => update
        .attr("class", d => _isLinkExecuted(d) ? "link-label executed" : "link-label")
        .text(d => d._liveLabel || d.label),
      exit => exit.remove()
    );

  // ── Nodes ──────────────────────────────────────────────────────────
  g.select(".nodes-layer")
    .selectAll("g.node")
    .data(S.nodes, d => d.id)
    .join(
      enter => {
        const ng = enter.append("g")
          .attr("class", d => `node node-${d.type}`)
          .call(d3.drag()
            .on("start", dragStart)
            .on("drag", dragging)
            .on("end", dragEnd))
          .on("click", (event, d) => onNodeClick(event, d))
          .on("mouseenter", (event, d) => {
            if (d.type === "start" || d.type === "end") return;
            S.hoverFocusId = d.id;
            applyPathHighlight();
          })
          .on("mouseleave", (event, d) => {
            if (S.hoverFocusId === d.id) {
              S.hoverFocusId = null;
              applyPathHighlight();
            }
          });

        // Box
        ng.append("rect")
          .attr("x", d => (d.type === "start" || d.type === "end") ? -40 : -NODE_W/2)
          .attr("y", d => (d.type === "start" || d.type === "end") ? -14 : -NODE_H/2)
          .attr("width",  d => (d.type === "start" || d.type === "end") ? 80 : NODE_W)
          .attr("height", d => (d.type === "start" || d.type === "end") ? 28 : NODE_H)
          .attr("rx", d => (d.type === "start" || d.type === "end") ? 14 : 5)
          .attr("fill", d => nodeColor(d))
          .attr("stroke", d => nodeStroke(d))
          .attr("stroke-width", 2);

        // Class name — top, bold (hidden for START/END sentinels)
        ng.append("text")
          .attr("class", "node-class-lbl")
          .attr("text-anchor", "middle")
          .attr("y", -8)
          .attr("font-size", 10)
          .attr("font-weight", "700")
          .attr("fill", "#c9d1d9")
          .attr("pointer-events", "none")
          .attr("user-select", "none")
          .text(d => (d.type === "start" || d.type === "end") ? "" : trunc(abbr(d.className), 20));

        // Method name — bottom, lighter (for START/END shows the label itself centered)
        ng.append("text")
          .attr("class", "node-method-lbl")
          .attr("text-anchor", "middle")
          .attr("y", d => (d.type === "start" || d.type === "end") ? 4 : 10)
          .attr("font-size", d => (d.type === "start" || d.type === "end") ? 11 : 10)
          .attr("font-weight", d => (d.type === "start" || d.type === "end") ? "700" : "400")
          .attr("fill", d => (d.type === "start") ? "#4ade80" : (d.type === "end") ? "#f87171" : "#79c0ff")
          .attr("font-family", "monospace")
          .attr("pointer-events", "none")
          .attr("user-select", "none")
          .text(d => (d.type === "start" || d.type === "end") ? d.methodName : trunc(d.methodName + "()", 22));

        // Expand/collapse badge — only shown when there's something to do
        const badge = ng.append("g")
          .attr("class", "badge-btn")
          .attr("transform", `translate(${NODE_W/2 - 18},${-NODE_H/2})`)
          .attr("cursor", "pointer")
          .attr("display", d => badgeText(d) ? null : "none")
          .on("click", (event, d) => {
            event.stopPropagation();
            if (d.expanded) {
              collapseNode(d.id);
            } else if (d.hasChildren) {
              openDrillModal(d);
            }
          });

        badge.append("rect")
          .attr("width", 18)
          .attr("height", 18)
          .attr("rx", 3)
          .attr("fill", "#21262d")
          .attr("stroke", "#374151")
          .attr("stroke-width", 1);

        badge.append("text")
          .attr("class", "expand-badge")
          .attr("text-anchor", "middle")
          .attr("dominant-baseline", "central")
          .attr("x", 9)
          .attr("y", 9)
          .attr("font-size", 13)
          .attr("font-weight", "700")
          .attr("fill", "#6b7280")
          .attr("pointer-events", "none")
          .text(d => badgeText(d));

        // Jump-to-source button — small icon on the bottom-right corner.
        // Hidden for START/END sentinels.
        const srcBtn = ng.append("g")
          .attr("class", "src-link-btn")
          .attr("transform", `translate(${NODE_W/2 - 18},${NODE_H/2 - 18})`)
          .attr("display", d => (d.type === "start" || d.type === "end") ? "none" : null)
          .attr("cursor", "pointer")
          .on("click", (event, d) => {
            event.stopPropagation();
            openSourceFor(d.className, d.methodName);
          });
        srcBtn.append("rect")
          .attr("width", 18)
          .attr("height", 18)
          .attr("rx", 3)
          .attr("fill", "#161b22")
          .attr("stroke", "#374151")
          .attr("stroke-width", 1);
        srcBtn.append("text")
          .attr("text-anchor", "middle")
          .attr("dominant-baseline", "central")
          .attr("x", 9)
          .attr("y", 9)
          .attr("font-size", 11)
          .attr("font-weight", "700")
          .attr("fill", "#6b7280")
          .attr("pointer-events", "none")
          .text("↗");
        srcBtn.append("title").text("Open this method in your editor (copies path to clipboard)");

        return ng;
      },
      update => {
        update.select("rect")
          .attr("fill", d => nodeColor(d))
          .attr("stroke", d => d.id === S.selectedNodeId ? "#fff" : nodeStroke(d))
          .attr("stroke-width", d => d.id === S.selectedNodeId ? 3 : 2);
        update.select(".badge-btn")
          .attr("display", d => badgeText(d) ? null : "none");
        update.select(".badge-btn .expand-badge")
          .text(d => badgeText(d));
        update.select(".node-class-lbl")
          .attr("fill", d => {
            if (d.type === "start" || d.type === "end") return "transparent";
            return (S._overlayMode && !d._executed) ? "#2d3748" : "#c9d1d9";
          });
        update.select(".node-method-lbl")
          .text(d => {
            if (d.type === "start" || d.type === "end") return d.methodName;
            const base = trunc(d.methodName + "()", 20);
            return (S._overlayMode && d._execDuration != null) ? base + `  ${d._execDuration}ms` : trunc(d.methodName + "()", 22);
          })
          .attr("fill", d => {
            if (d.type === "start") return "#4ade80";
            if (d.type === "end")   return "#f87171";
            if (S._overlayMode) return d._executed ? "#4ade80" : "#2d3748";
            return "#79c0ff";
          });
        return update;
      },
      exit => exit.remove()
    );

  // Keep the path highlight in sync after every render so new nodes inherit it.
  applyPathHighlight();
}

// ── Tick: position links and nodes ────────────────────────────────────
function ticked() {
  const g = d3.select("#graph-root");
  g.selectAll("line.link")
    .attr("x1", d => d.source.x)
    .attr("y1", d => d.source.y)
    .attr("x2", d => {
      const dx = d.target.x - d.source.x;
      const dy = d.target.y - d.source.y;
      const dist = Math.sqrt(dx*dx + dy*dy) || 1;
      return d.target.x - (dx/dist) * rectEdge(dx/dist, dy/dist);
    })
    .attr("y2", d => {
      const dx = d.target.x - d.source.x;
      const dy = d.target.y - d.source.y;
      const dist = Math.sqrt(dx*dx + dy*dy) || 1;
      return d.target.y - (dy/dist) * rectEdge(dx/dist, dy/dist);
    });

  g.selectAll("text.link-label")
    .attr("x", d => ((d.source.x||0) + (d.target.x||0)) / 2 + 8)
    .attr("y", d => ((d.source.y||0) + (d.target.y||0)) / 2);

  g.selectAll("g.node").attr("transform", d => `translate(${d.x},${d.y})`);
}

// Distance from rect center to edge in direction (nx, ny)
function rectEdge(nx, ny) {
  const hw = NODE_W/2 + 6;
  const hh = NODE_H/2 + 6;
  const ax = Math.abs(nx), ay = Math.abs(ny);
  if (ax < 0.001) return hh;
  if (ay < 0.001) return hw;
  return Math.min(hw/ax, hh/ay);
}

// ── Node expand ────────────────────────────────────────────────────────
async function onNodeClick(event, d) {
  event.stopPropagation();
  highlightNode(d.id);
  if (S.traceMode) {
    if (S._overlayMode) {
      // Static overlay: show method detail if executed, else show static scenarios
      if (d._execMethod) showMethodDetail(d._execMethod);
      else await openPanel(d.className, d.methodName);
    } else {
      // Raw span tree: expand on click + show span detail
      if (!d.expanded && d.hasChildren) expandTraceNode(d.id);
      if (d._span) showSpanDetail(d._span);
    }
    return;
  }
  if (!d.expanded) await expandNode(d.id);
  setFocus(d.id, {center: true});
  await openPanel(d.className, d.methodName);
}

async function expandNode(nodeId) {
  const node = S.nodes.find(n => n.id === nodeId);
  if (!node || node.expanded) return;
  node.expanded = true;

  try {
    const data = await api(`/api/scenarios/${encodeURIComponent(node.className)}/${encodeURIComponent(node.methodName)}`);
    const calls = data.calls || [];
    const relevant = calls.filter(c => c.node_type !== "external");

    if (relevant.length === 0) {
      node.hasChildren = false;
      node.complexity = data.complexity || 1;
      renderGraphElements();
      return;
    }

    relevant.forEach((call, i) => {
      const childId = `${call.class_name}.${call.method_name}`;
      if (childId === nodeId) return;

      let childNode = S.nodes.find(n => n.id === childId);
      if (!childNode) {
        childNode = {
          id: childId,
          className: call.class_name,
          methodName: call.method_name,
          type: call.node_type,
          complexity: 1,
          expanded: false,
          hasChildren: call.node_type !== "repository",
          expandedBy: nodeId,
          // Initial guess — computeTreeLayout will recompute final positions.
          x: node.x,
          y: node.y + ROW_H,
          callOrder: i + 1,
        };
        S.nodes.push(childNode);
      }

      // Always link the child to its parent (the method that invokes it),
      // not to a previous sibling. The tree layout fans siblings horizontally.
      const sourceId = nodeId;
      const linkKey = `${sourceId}-${childId}`;
      if (!S.links.find(l => (l.source.id||l.source)+"-"+(l.target.id||l.target) === linkKey)) {
        const parts = [];
        if (call.args_abbr) parts.push(`(${call.args_abbr})`);
        if (call.assigned_to && call.assigned_to !== "↩ return") parts.push(`→ ${call.assigned_to}`);
        else if (call.assigned_to === "↩ return") parts.push("↩");
        S.links.push({
          source: sourceId, target: childId,
          always: call.always, seq: false,
          callOrder: i + 1,
          label: parts.join(" "),
        });
      }
    });

    node.hasChildren = true;
    node.complexity = data.complexity || 1;

    reLayout();
    renderGraphElements();

  } catch (err) {
    console.warn("expand failed:", nodeId, err);
    node.hasChildren = false;
    renderGraphElements();
  }
}

// reLayout: recompute tree positions and update simulation link refs
function reLayout() {
  computeTreeLayout();
  S.simulation.nodes(S.nodes);
  S.simulation.force("link").links(S.links);
  S.simulation.alpha(0).restart();  // resolves link source/target refs, no physics
}

function badgeText(d) {
  if (d.type === "start" || d.type === "end") return "";
  if (d.expanded) return "−";
  if (d.hasChildren) return "+";
  return "";
}

function collapseNode(nodeId) {
  // Collapse all descendants reachable from this node — but keep any that
  // also have a separate incoming link from outside the collapsed subtree
  // (so collapsing one branch doesn't blow away another branch that happens
  // to converge on the same child).
  const outgoing = new Map();  // src -> [tgt]
  const incoming = new Map();  // tgt -> [src]
  S.links.forEach(l => {
    const src = l.source.id || l.source;
    const tgt = l.target.id || l.target;
    if (!outgoing.has(src)) outgoing.set(src, []);
    outgoing.get(src).push(tgt);
    if (!incoming.has(tgt)) incoming.set(tgt, []);
    incoming.get(tgt).push(src);
  });

  // Reachable from nodeId (excluding nodeId itself).
  const reachable = new Set();
  const queue = [nodeId];
  while (queue.length) {
    const cur = queue.shift();
    for (const tgt of outgoing.get(cur) || []) {
      if (tgt !== nodeId && !reachable.has(tgt)) {
        reachable.add(tgt);
        queue.push(tgt);
      }
    }
  }

  // Iteratively prune: a node is safe to remove only if every incoming
  // edge comes from another node in the to-remove set (or from nodeId itself).
  // Keep iterating until the set stabilizes.
  const toRemove = new Set(reachable);
  let changed = true;
  while (changed) {
    changed = false;
    for (const id of Array.from(toRemove)) {
      const parents = incoming.get(id) || [];
      const externalParent = parents.find(p => p !== nodeId && !toRemove.has(p));
      if (externalParent) {
        toRemove.delete(id);
        changed = true;
      }
    }
  }

  // Remove nodes and any links touching them.
  S.nodes = S.nodes.filter(n => !toRemove.has(n.id));
  S.links = S.links.filter(l => {
    const src = l.source.id || l.source;
    const tgt = l.target.id || l.target;
    if (toRemove.has(src) || toRemove.has(tgt)) return false;
    // Also drop links that originate at nodeId pointing into the removed set —
    // they're handled above. And drop links from nodeId to any kept child of
    // the collapsed subtree (we don't want to "skip-link" past the collapse).
    if (src === nodeId && reachable.has(tgt)) return false;
    return true;
  });

  // Reset the collapsed node so the "+" badge shows up.
  const node = S.nodes.find(n => n.id === nodeId);
  if (node) {
    node.expanded = false;
    node.hasChildren = true;
  }

  // Close panel if it was showing a removed node.
  const topFrame = S.panelStack[S.panelStack.length - 1];
  if (topFrame) {
    const topId = `${topFrame.className}.${topFrame.methodName}`;
    if (toRemove.has(topId)) closePanel();
  }

  reLayout();
  renderGraphElements();
}

function highlightNode(id) {
  S.selectedNodeId = id;
  d3.select("#graph-root").selectAll("g.node rect")
    .attr("stroke", d => d.id === id ? "#fff" : nodeStroke(d))
    .attr("stroke-width", d => d.id === id ? 3 : 2);
}

// ── Focus / breadcrumb / path highlight / centering ────────────────────

function setFocus(nodeId, opts) {
  opts = opts || {};
  S.focusId = nodeId;
  highlightNode(nodeId);
  renderBreadcrumb();
  applyPathHighlight();
  if (opts.center) centerOnNode(nodeId, 500);
}

function getAncestorChain(nodeId) {
  if (!nodeId) return [];
  const parentOf = new Map();
  S.links.forEach(l => {
    const src = l.source.id || l.source;
    const tgt = l.target.id || l.target;
    if (!parentOf.has(tgt)) parentOf.set(tgt, src);
  });
  const chain = [nodeId];
  let cur = nodeId;
  const seen = new Set([cur]);
  while (parentOf.has(cur)) {
    const p = parentOf.get(cur);
    if (seen.has(p)) break;            // cycle safety
    if (p === "__GRAPH_START__") break;  // stop before the START pill
    chain.unshift(p);
    seen.add(p);
    cur = p;
  }
  return chain;
}

function renderBreadcrumb() {
  const host = document.getElementById("graph-breadcrumb");
  if (!host) return;
  if (!S.focusId || S.focusId === "__GRAPH_START__") { host.innerHTML = ""; return; }

  const chain = getAncestorChain(S.focusId);
  if (!chain.length) { host.innerHTML = ""; return; }

  const parts = [];
  chain.forEach((id, i) => {
    const node = S.nodes.find(n => n.id === id);
    if (!node) return;
    if (i > 0) parts.push('<span class="crumb-sep">›</span>');
    const isCurrent = (i === chain.length - 1);
    parts.push(
      `<span class="crumb${isCurrent ? " current" : ""}" data-nid="${escAttr(id)}" title="${escAttr(id)}">` +
      `<span class="crumb-class">${escHtml(node.className)}</span>` +
      `<span class="crumb-method">.${escHtml(node.methodName)}()</span>` +
      `</span>`
    );
  });
  host.innerHTML = parts.join("");

  host.querySelectorAll(".crumb").forEach(el => {
    if (el.classList.contains("current")) return;
    el.addEventListener("click", () => {
      const nid = el.getAttribute("data-nid");
      setFocus(nid, {center: true});
    });
  });
}

function applyPathHighlight() {
  const activeId = S.hoverFocusId || S.focusId;
  if (!activeId || activeId === "__GRAPH_START__") {
    d3.select("#graph-root").selectAll("g.node").classed("dim", false).classed("in-path", false);
    d3.select("#graph-root").selectAll("line.link").classed("dim", false).classed("in-path", false);
    d3.select("#graph-root").selectAll("text.link-label").classed("dim", false).classed("in-path", false);
    return;
  }
  const chain = new Set(getAncestorChain(activeId));
  chain.add("__GRAPH_START__");

  d3.select("#graph-root").selectAll("g.node")
    .classed("dim", d => !chain.has(d.id))
    .classed("in-path", d => chain.has(d.id));

  const linkInPath = l => {
    const src = l.source.id || l.source;
    const tgt = l.target.id || l.target;
    return chain.has(src) && chain.has(tgt);
  };
  d3.select("#graph-root").selectAll("line.link")
    .classed("dim", d => !linkInPath(d))
    .classed("in-path", d => linkInPath(d));
  d3.select("#graph-root").selectAll("text.link-label")
    .classed("dim", d => !linkInPath(d))
    .classed("in-path", d => linkInPath(d));
}

function centerOnNode(nodeId, durationMs) {
  if (!S.zoom) return;
  const node = S.nodes.find(n => n.id === nodeId);
  if (!node) return;

  // Find the bounding box of this node + its currently-shown children, so an
  // expansion brings the whole new fan into view rather than just the parent.
  const subtree = [node];
  const childrenOf = new Map();
  S.links.forEach(l => {
    const src = l.source.id || l.source;
    const tgt = l.target.id || l.target;
    if (!childrenOf.has(src)) childrenOf.set(src, []);
    childrenOf.get(src).push(tgt);
  });
  for (const cid of (childrenOf.get(nodeId) || [])) {
    const c = S.nodes.find(n => n.id === cid);
    if (c) subtree.push(c);
  }

  fitNodesToView(subtree, durationMs || 500, {minScale: 0.6, maxScale: 1.1, padding: 80});
}

function fitGraphToView(durationMs) {
  fitNodesToView(S.nodes, durationMs || 600, {minScale: 0.2, maxScale: 1.2, padding: 60});
}

function fitNodesToView(nodes, durationMs, opts) {
  if (!nodes || !nodes.length || !S.zoom) return;
  opts = opts || {};
  const padding  = opts.padding  != null ? opts.padding  : 60;
  const minScale = opts.minScale != null ? opts.minScale : 0.2;
  const maxScale = opts.maxScale != null ? opts.maxScale : 1.2;

  const svgEl = document.getElementById("graph-svg");
  const W = svgEl.clientWidth  || 900;
  const H = svgEl.clientHeight || 600;

  const xs = nodes.map(n => n.x || 0);
  const ys = nodes.map(n => n.y || 0);
  const minX = Math.min(...xs) - NODE_W/2 - padding;
  const maxX = Math.max(...xs) + NODE_W/2 + padding;
  const minY = Math.min(...ys) - NODE_H/2 - padding;
  const maxY = Math.max(...ys) + NODE_H/2 + padding;
  const w = Math.max(1, maxX - minX);
  const h = Math.max(1, maxY - minY);

  const scale = Math.min(maxScale, Math.max(minScale, Math.min(W/w, H/h)));
  const tx = W/2 - ((minX + maxX) / 2) * scale;
  const ty = H/2 - ((minY + maxY) / 2) * scale;

  d3.select("#graph-svg")
    .transition().duration(durationMs)
    .call(S.zoom.transform, d3.zoomIdentity.translate(tx, ty).scale(scale));
}

function resetGraph() {
  if (!S.rootEndpointNodeId) return;
  collapseNode(S.rootEndpointNodeId);
  setFocus(S.rootEndpointNodeId, {center: true});
}

// Toast for "source path copied"
function showSrcToast(msg) {
  let toast = document.getElementById("src-toast");
  if (!toast) {
    toast = document.createElement("div");
    toast.id = "src-toast";
    document.body.appendChild(toast);
  }
  toast.textContent = msg;
  toast.classList.add("show");
  clearTimeout(showSrcToast._t);
  showSrcToast._t = setTimeout(() => toast.classList.remove("show"), 1800);
}

async function openSourceFor(className, methodName) {
  try {
    const info = await api(`/api/source/${encodeURIComponent(className)}/${encodeURIComponent(methodName)}`);
    const line = info.startLine || 1;
    const path = info.sourcePath || "";
    if (!path) { showSrcToast("Source path not available"); return; }

    // Try VS Code's URL handler; copy path on top so the user always has it.
    const vscodeUrl = `vscode://file/${path}:${line}`;
    if (navigator.clipboard) {
      try { await navigator.clipboard.writeText(`${path}:${line}`); } catch (_) {}
    }
    // Attempt to launch the editor. If nothing handles the URL the user still
    // has the path on their clipboard.
    window.open(vscodeUrl, "_self");
    showSrcToast(`Copied  ${path}:${line}`);
  } catch (err) {
    console.warn("openSource failed", err);
    showSrcToast("Source lookup failed");
  }
}

function escAttr(s) { return String(s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c])); }

// ── Drag — update node position directly (no physics) ─────────────────
function dragStart(event, d) { d._dragging = true; }
function dragging(event, d) {
  d.x = event.x; d.y = event.y;
  ticked();   // immediately repaint without waiting for simulation
}
function dragEnd(event, d) { d._dragging = false; }

// ── Node visuals ───────────────────────────────────────────────────────
function nodeColor(d) {
  if (d.type === "start") return "#0c2a0c";
  if (d.type === "end")   return "#1a0e0e";
  if (S._overlayMode) {
    if (d._executed) return "#052e16";
    return "#090d12";
  }
  if (d.type === "repository") return "#0d1117";
  const c = d.complexity || 1;
  if (c >= 6) return "#450a0a";
  if (c >= 4) return "#431407";
  if (c >= 2) return "#422006";
  return "#0c1a2e";
}

function nodeStroke(d) {
  if (d.type === "start") return "#22c55e";
  if (d.type === "end")   return "#ef4444";
  if (S._overlayMode) {
    if (d._executed) return "#22c55e";
    return "#1e2430";
  }
  if (d.type === "repository") return "#374151";
  const c = d.complexity || 1;
  if (c >= 6) return "#ef4444";
  if (c >= 4) return "#f97316";
  if (c >= 2) return "#eab308";
  return "#3b82f6";
}

// ── Scenario panel ─────────────────────────────────────────────────────
async function openPanel(className, methodName) {
  const top = S.panelStack[S.panelStack.length - 1];
  if (!top || top.className !== className || top.methodName !== methodName) {
    S.panelStack.push({ className, methodName });
  }
  await renderPanel();
}

async function renderPanel() {
  if (!S.panelStack.length) return;

  const { className, methodName } = S.panelStack[S.panelStack.length - 1];
  const panel = document.getElementById("scenario-panel");
  panel.classList.remove("panel-closed");

  // Breadcrumb
  const bc = document.getElementById("panel-breadcrumb");
  bc.innerHTML = S.panelStack.map((f, i) => {
    const label = `${abbr(f.className)}.${f.methodName}`;
    if (i < S.panelStack.length - 1) {
      return `<span class="bc-link" data-idx="${i}">${escHtml(label)}</span>`;
    }
    return `<span class="bc-cur">${escHtml(label)}</span>`;
  }).join('<span class="bc-sep"> › </span>');

  bc.querySelectorAll(".bc-link[data-idx]").forEach(el => {
    el.addEventListener("click", () => {
      S.panelStack = S.panelStack.slice(0, parseInt(el.dataset.idx) + 1);
      renderPanel();
    });
  });

  // Title + back button
  const titleEl = document.getElementById("panel-method-title");
  titleEl.innerHTML = `
    ${S.panelStack.length > 1 ? `<button class="back-btn" id="panel-back">← back</button>` : ""}
    <span class="panel-class">${escHtml(className)}</span><span class="panel-dot">.</span><span class="panel-meth">${escHtml(methodName)}()</span>
  `;
  document.getElementById("panel-back")?.addEventListener("click", () => {
    S.panelStack.pop();
    if (S.panelStack.length) renderPanel();
    else closePanel();
  });

  // Body
  const body = document.getElementById("panel-body");
  body.innerHTML = `<div class="loading"><div class="spinner"></div> Analysing…</div>`;

  try {
    const data = await api(`/api/scenarios/${encodeURIComponent(className)}/${encodeURIComponent(methodName)}`);
    body.innerHTML = renderScenarios(data);
    body.querySelectorAll(".call-link[data-class][data-method]").forEach(el => {
      el.addEventListener("click", () => {
        S.panelStack.push({ className: el.dataset.class, methodName: el.dataset.method });
        highlightNode(`${el.dataset.class}.${el.dataset.method}`);
        renderPanel();
      });
    });
  } catch (err) {
    body.innerHTML = `<div class="error-msg">${escHtml(String(err))}</div>`;
  }
}

function renderScenarios(data) {
  const scenarios = data.scenarios || [];
  const calls = data.calls || [];

  const complexityLabel = ["", "1 path", "2 paths", "3 paths", "4 paths", "5 paths"][Math.min(data.complexity, 5)]
    || `${data.complexity} paths`;

  let html = `<div class="panel-complexity">
    <span class="heat-dot" style="background:${heatColor(data.complexity)}"></span>
    ${escHtml(complexityLabel)}
  </div>`;

  if (scenarios.length) {
    html += `<div class="panel-section-title">Scenarios</div>`;
    html += scenarios.map(s => {
      const condHtml = s.conditions.length
        ? s.conditions.map((c, i) => {
            const neg = s.negate?.[i];
            return `<div class="scenario-cond ${neg?"neg":"pos"}">
              <span class="cond-icon">${neg ? "✗" : "✓"}</span> ${escHtml(c)}
            </div>`;
          }).join("")
        : `<div class="scenario-cond pos"><span class="cond-icon">→</span> Always</div>`;

      const outcomeClass = s.outcomeType === "throw" ? "outcome-throw" : "outcome-return";
      const outcomeIcon  = s.outcomeType === "throw" ? "⚠" : "↩";

      return `<div class="scenario-card">
        <div class="scenario-label">${escHtml(s.label)}</div>
        <div class="scenario-conditions">${condHtml}</div>
        <div class="scenario-outcome ${outcomeClass}">
          <span class="outcome-icon">${outcomeIcon}</span>
          <span class="outcome-type">${escHtml(s.outcomeType.toUpperCase())}</span>
          <code class="outcome-val">${escHtml(s.outcome)}</code>
        </div>
      </div>`;
    }).join("");
  }

  const serviceCalls = calls.filter(c => c.node_type !== "external");
  if (serviceCalls.length) {
    html += `<div class="panel-section-title">Calls</div>`;
    html += `<div class="calls-list">`;
    html += serviceCalls.map(c => {
      const isDb   = c.node_type === "repository";
      const isSelf = c.node_type === "self";
      const clickable = !isDb && !isSelf;
      const typeIcon = isDb ? "🗄" : isSelf ? "↺" : "→";

      return `<div class="call-row">
        <span class="call-icon">${typeIcon}</span>
        <span class="call-target ${clickable ? "call-link" : ""}"
              ${clickable ? `data-class="${escHtml(c.class_name)}" data-method="${escHtml(c.method_name)}"` : ""}>
          ${escHtml(c.class_name)}<span class="call-dot">.</span>${escHtml(c.method_name)}()
        </span>
        ${c.always ? `<span class="always-badge">always</span>` : `<span class="cond-badge">conditional</span>`}
        ${isDb ? `<span class="db-tag">DB</span>` : ""}
      </div>`;
    }).join("");
    html += `</div>`;
  }

  return html;
}

function heatColor(complexity) {
  if (complexity >= 6) return "#ef4444";
  if (complexity >= 4) return "#f97316";
  if (complexity >= 2) return "#eab308";
  return "#3b82f6";
}

function closePanel() {
  document.getElementById("scenario-panel").classList.add("panel-closed");
  S.panelStack = [];
  S.selectedNodeId = null;
  d3.select("#graph-root").selectAll("g.node rect")
    .attr("stroke", d => nodeStroke(d))
    .attr("stroke-width", 2);
}

// ── Entity overlay ─────────────────────────────────────────────────────
async function openEntityOverlay(name) {
  document.getElementById("overlay-title").textContent = name;
  document.getElementById("overlay-body").innerHTML = `<div class="loading"><div class="spinner"></div></div>`;
  document.getElementById("overlay").classList.remove("hidden");
  try {
    const entity = await api(`/api/entity/${encodeURIComponent(name)}`);
    document.getElementById("overlay-body").innerHTML = renderEntityDetail(entity);
  } catch (e) {
    document.getElementById("overlay-body").innerHTML = `<div class="error-msg">${escHtml(String(e))}</div>`;
  }
}
function closeOverlay() { document.getElementById("overlay").classList.add("hidden"); }

function renderEntityDetail(entity) {
  const multiFields = entity.fields.filter(f => f.multiUse);
  const normalFields = entity.fields.filter(f => !f.multiUse);
  const renderFields = (fields, heading) => {
    if (!fields.length) return "";
    return `${heading ? `<h3 class="section-heading">${heading}</h3>` : ""}
    <table class="fields-table">
      <thead><tr><th>Field</th><th>Type</th><th>Column</th><th>Used in services</th></tr></thead>
      <tbody>${fields.map(f => `<tr>
        <td><span class="field-name">${escHtml(f.name)}</span>${f.multiUse?'<span class="multi-use-flag">multi-use</span>':""}</td>
        <td><span class="field-type">${escHtml(f.type)}</span></td>
        <td><span class="field-col">${escHtml(f.column)}</span></td>
        <td>${(f.usedIn||[]).map(s=>`<span class="usage-chip">${escHtml(s)}</span>`).join("")}</td>
      </tr>`).join("")}</tbody>
    </table>`;
  };
  return `<div style="margin-bottom:10px"><span style="color:#8b949e;font-size:12px">Table: </span>
    <code style="color:#d2a8ff;font-size:12px">${escHtml(entity.tableName)}</code></div>
    ${renderFields(multiFields, multiFields.length ? "Multi-use fields" : "")}
    ${renderFields(normalFields, multiFields.length ? "Other fields" : "")}`;
}

// ── Tabs / search ──────────────────────────────────────────────────────
function bindTabs() {
  // Panel IDs are singular ("endpoint-list", "entity-list") but tab keys are
  // plural ("endpoints", "entities"). Map between them.
  const PANEL_ID = { endpoints: "endpoint-list", entities: "entity-list" };

  document.querySelectorAll(".tab-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      S.activeTab = btn.dataset.tab;
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
      const panelId = PANEL_ID[S.activeTab] || `${S.activeTab}-list`;
      document.getElementById(panelId)?.classList.add("active");
    });
  });
}
function bindSearch() {
  document.getElementById("search").addEventListener("input", e => {
    S.searchQuery = e.target.value;
    renderEndpointList();
    renderEntityList();
  });
}

// ── Helpers ────────────────────────────────────────────────────────────
async function api(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
  return r.json();
}
function escHtml(s) {
  return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
}
function abbr(s) {
  return s.replace("ServiceImpl","Svc").replace("Controller","Ctrl").replace("Repository","Repo").replace("Manager","Mgr");
}
function trunc(s, n) {
  return s.length > n ? s.slice(0, n-1) + "…" : s;
}

// ── Live Debugger ───────────────────────────────────────────────────────

function initLiveDebugger() {
  // Tab switching is the live on/off control now.
  document.querySelectorAll(".view-tab[data-view]").forEach(btn => {
    btn.addEventListener("click", () => setActiveView(btn.dataset.view));
  });

  document.getElementById("clear-traces-btn").addEventListener("click", async () => {
    try { await fetch("/api/traces", { method: "DELETE" }); } catch (_) {}
    S.liveTraces = [];
    S.activeTraceId = null;
    S._activeTrace = null;
    S._activeMethodIdx = null;
    renderTraceStrip([]);
    updateLiveTabCount(0);
    const titleEl = document.getElementById("wf-title");
    if (titleEl) titleEl.textContent = "Pick a request above to inspect its call timeline";
    const metaEl = document.getElementById("wf-meta");
    if (metaEl) metaEl.textContent = "";
    const body = document.getElementById("wf-body");
    if (body) body.innerHTML = "";
  });

  document.getElementById("show-setup-btn").addEventListener("click", showSetupModal);
  document.getElementById("setup-modal-close").addEventListener("click", () => {
    document.getElementById("debug-setup-modal").classList.add("hidden");
  });
  document.getElementById("debug-setup-modal").addEventListener("click", e => {
    if (e.target === document.getElementById("debug-setup-modal"))
      document.getElementById("debug-setup-modal").classList.add("hidden");
  });

  document.querySelectorAll(".copy-btn[data-target]").forEach(btn => {
    btn.addEventListener("click", () => {
      const el = document.getElementById(btn.dataset.target);
      navigator.clipboard.writeText(el.textContent || el.innerText).then(() => {
        btn.textContent = "Copied!";
        setTimeout(() => { btn.textContent = "Copy"; }, 1500);
      });
    });
  });
}

function setActiveView(name) {
  const isLive = (name === "live");

  // Tabs visual state
  document.querySelectorAll(".view-tab[data-view]").forEach(t => {
    t.classList.toggle("active", t.dataset.view === name);
  });
  document.getElementById("static-view").classList.toggle("active", !isLive);
  document.getElementById("live-view").classList.toggle("active",   isLive);
  document.getElementById("static-actions").classList.toggle("hidden",  isLive);
  document.getElementById("live-actions").classList.toggle("hidden",  !isLive);

  if (isLive) {
    startLivePolling();
    // Wait one frame so the canvas has measurable dimensions, then draw.
    requestAnimationFrame(() => {
      if (S._activeTrace) renderFlameChart(S._activeTrace);
    });
  } else {
    stopLivePolling();
  }
}

function startLivePolling() {
  if (S.liveActive) return;
  S.liveActive = true;
  document.getElementById("live-tab-dot").classList.remove("hidden");
  pollTraces();
  S.liveInterval = setInterval(pollTraces, 2000);
}

function stopLivePolling() {
  S.liveActive = false;
  if (S.liveInterval) clearInterval(S.liveInterval);
  S.liveInterval = null;
  document.getElementById("live-tab-dot").classList.add("hidden");
}

function updateLiveTabCount(n) {
  const el = document.getElementById("live-tab-count");
  if (!el) return;
  if (n > 0) {
    el.textContent = String(n);
    el.classList.remove("hidden");
  } else {
    el.classList.add("hidden");
  }
}

async function pollTraces() {
  try {
    const traces = await api("/api/traces");
    const changed = JSON.stringify(traces.map(t => t.traceId)) !==
                    JSON.stringify(S.liveTraces.map(t => t.traceId));
    if (changed) {
      S.liveTraces = traces;
      renderTraceList(traces);
      const apiCount = traces.filter(t => HTTP_VERBS.has(t.httpMethod)).length;
      updateLiveTabCount(apiCount);
    }
  } catch (_) {}
}

const HTTP_VERBS = new Set(["GET","POST","PUT","DELETE","PATCH","HEAD","OPTIONS"]);

function renderTraceList(traces) {
  // Backwards-compat shim — the strip is the new home.
  renderTraceStrip(traces);
}

function renderTraceStrip(traces) {
  const el = document.getElementById("trace-strip");
  if (!el) return;
  const apiTraces = traces.filter(t => HTTP_VERBS.has(t.httpMethod));
  if (!apiTraces.length) {
    el.innerHTML = `<div class="trace-strip-empty">No API calls captured yet — make a request to your app while the FlowMap agent is attached.</div>`;
    return;
  }
  el.innerHTML = apiTraces.map(t => {
    const d    = new Date(t.ts);
    const time = d.toLocaleTimeString("en-GB", { hour12: false });
    const date = d.toLocaleDateString("en-GB", { day:"2-digit", month:"short" });
    const status      = t.httpStatus || 0;
    const statusClass = status >= 400 ? "err" : "ok";
    const methodColor = { GET:"method-GET", POST:"method-POST", PUT:"method-PUT",
                          DELETE:"method-DELETE", PATCH:"method-PATCH" }[t.httpMethod] || "method-ANY";
    const active = t.traceId === S.activeTraceId ? " active" : "";
    return `<div class="trace-chip${active}" data-traceid="${escHtml(t.traceId)}" title="${escHtml(t.endpoint)}">
      <div class="chip-ts">
        <span class="chip-ts-time">${escHtml(time)}</span>
        <span class="chip-ts-date">${escHtml(date)}</span>
      </div>
      <span class="chip-method method-badge ${methodColor}">${escHtml(t.httpMethod)}</span>
      <span class="chip-path">${escHtml(t.endpoint)}</span>
      <span class="chip-status ${statusClass}">${status || "?"}</span>
      <span class="chip-dur">${t.durationMs}ms</span>
    </div>`;
  }).join("");

  el.querySelectorAll(".trace-chip[data-traceid]").forEach(row => {
    row.addEventListener("click", () => {
      const trace = S.liveTraces.find(t => t.traceId === row.dataset.traceid);
      if (trace) onTraceClick(trace);
    });
  });
}

async function onTraceClick(trace) {
  S.activeTraceId = trace.traceId;
  S._activeTrace  = trace;
  S._activeMethodIdx = null;
  renderTraceStrip(S.liveTraces);
  renderWaterfall(trace);
}

// ── Waterfall (one row per method, Chrome DevTools style) ─────────────────

function _tierFor(method) {
  const cls = method.className || "";
  if (method.exception || method.error) return { key: "error",   color: "#f87171" };
  if (cls.endsWith("Controller"))                              return { key: "controller", color: "#3b82f6" };
  if (cls.endsWith("Repository") || cls.endsWith("Repo"))      return { key: "repository", color: "#fb923c" };
  if (cls.endsWith("Manager") || cls.endsWith("Mgr"))          return { key: "manager",    color: "#a78bfa" };
  if (cls.endsWith("Util") || cls.endsWith("Mapper") || cls.endsWith("Helper") || cls.endsWith("Validator"))
                                                               return { key: "util",       color: "#22d3ee" };
  if (cls.endsWith("ServiceImpl") || cls.endsWith("Service"))  return { key: "service",    color: "#22c55e" };
  return { key: "other", color: "#6b7280" };
}

// Kept as an alias for any old callers (drawer-resize handler used to call this).
function renderFlameChart(trace) { renderWaterfall(trace); }

function renderWaterfall(trace) {
  const titleEl  = document.getElementById("wf-title");
  const metaEl   = document.getElementById("wf-meta");
  const legendEl = document.getElementById("wf-legend");
  const body     = document.getElementById("wf-body");
  if (!body) return;

  const methods = trace.methods || [];
  titleEl.textContent = `${trace.httpMethod} ${trace.endpoint}`;
  metaEl.textContent  = `${trace.durationMs}ms · ${methods.length} calls`;

  legendEl.innerHTML = [
    ["#3b82f6", "Controller"],
    ["#22c55e", "Service"],
    ["#22d3ee", "Util/Mapper"],
    ["#a78bfa", "Manager"],
    ["#fb923c", "Repository"],
    ["#f87171", "Error"],
  ].map(([c, l]) => `<span><span class="wf-legend-dot" style="background:${c}"></span>${l}</span>`).join("");

  if (!methods.length) {
    body.innerHTML = `<div class="flame-empty">No method calls captured for this request — make sure the FlowMap agent is attached and the request actually went through @Service classes.</div>`;
    return;
  }

  // Time axis. Some traces have no startMs (old agents); synthesize sequentially.
  const hasStartMs = methods.some(m => (m.startMs || 0) > 0);
  if (!hasStartMs) {
    let acc = 0;
    methods.forEach(m => { m._synStart = acc; acc += Math.max(1, m.durationMs || 0); });
  }
  const start = m => hasStartMs ? (m.startMs || 0) : (m._synStart || 0);
  const t0 = Math.min(...methods.map(start));
  const totalMs = Math.max(1,
    trace.durationMs || 0,
    ...methods.map(m => start(m) + (m.durationMs || 0) - t0));

  const rows = methods.map((m, i) => {
    const tier = _tierFor(m);
    const startPct  = ((start(m) - t0) / totalMs) * 100;
    const widthPct  = Math.max(0.6, ((m.durationMs || 0) / totalMs) * 100);
    const indentPx  = (m.depth || 0) * 14;
    const cls       = (m.className || "").replace(/Impl$/, "");
    const errClass  = (m.exception || m.error) ? " err" : "";
    const active    = (S._activeMethodIdx === i) ? " active" : "";
    return `
      <div class="wf-row${errClass}${active}" data-mi="${i}">
        <div class="wf-label" title="${escHtml(m.className)}.${escHtml(m.methodName)}">
          <span class="wf-indent" style="width:${indentPx}px"></span>
          <span class="wf-tier-dot" style="background:${tier.color}"></span>
          <span class="wf-class">${escHtml(cls)}</span><span class="wf-dotsep">.</span><span class="wf-method">${escHtml(m.methodName)}()</span>
          ${(m.exception || m.error) ? `<span class="wf-exc-tag">✕ ${escHtml((m.exception && m.exception.class) || m.error || "error")}</span>` : ""}
        </div>
        <div class="wf-track">
          <div class="wf-bar" style="left:${startPct.toFixed(2)}%;width:${widthPct.toFixed(2)}%;background:${tier.color}33;border:1px solid ${tier.color}"></div>
        </div>
        <div class="wf-dur">${m.durationMs}ms</div>
      </div>`;
  }).join("");

  body.innerHTML = rows;

  body.querySelectorAll(".wf-row[data-mi]").forEach(row => {
    row.addEventListener("click", () => {
      const idx = parseInt(row.dataset.mi, 10);
      S._activeMethodIdx = idx;
      body.querySelectorAll(".wf-row").forEach(r => r.classList.remove("active"));
      row.classList.add("active");
      showMethodDetail(methods[idx]);
    });
    row.addEventListener("mouseenter", e => _showWfTooltip(e, methods[parseInt(row.dataset.mi, 10)]));
    row.addEventListener("mouseleave", _hideWfTooltip);
    row.addEventListener("mousemove", e => _moveWfTooltip(e));
  });
}

function initFlameInteractions() {
  // Retained for the boot-time call. Waterfall uses per-row handlers.
}

function _showWfTooltip(e, m) {
  if (!m) return;
  const tip = document.getElementById("flame-tooltip");
  if (!tip) return;
  const exc = m.exception ? `  ✕ ${escHtml((m.exception && m.exception.class) || "error")}` : "";
  tip.innerHTML = `<b>${escHtml(m.className)}.${escHtml(m.methodName)}</b>  <span style="color:#8b949e">${m.durationMs}ms · depth ${m.depth || 0}</span>${exc}`;
  tip.classList.remove("hidden");
  _moveWfTooltip(e);
}
function _hideWfTooltip() {
  const tip = document.getElementById("flame-tooltip");
  if (tip) tip.classList.add("hidden");
}
function _moveWfTooltip(e) {
  const tip = document.getElementById("flame-tooltip");
  if (!tip || tip.classList.contains("hidden")) return;
  const live = document.getElementById("live-view");
  const r = live.getBoundingClientRect();
  let left = e.clientX - r.left + 14;
  let top  = e.clientY - r.top + 14;
  const tw = tip.offsetWidth || 240;
  if (left + tw > r.width) left = r.width - tw - 8;
  tip.style.left = left + "px";
  tip.style.top  = top + "px";
}

// renderTraceDetail replaced by showSpanDetail + showTraceGraph below

async function showSetupModal() {
  const modal = document.getElementById("debug-setup-modal");
  modal.classList.remove("hidden");

  try {
    const data = await api("/api/traces/setup");
    if (data.flowmapAgentArgs) {
      document.getElementById("setup-flowmap-args").textContent = data.flowmapAgentArgs;
    }
    if (data.agentEndpoint) {
      document.getElementById("setup-agent-endpoint").textContent = data.agentEndpoint;
    }
    document.getElementById("setup-build-cmd").textContent =
      `cd ~/Documents/personal-proj/flowmap/flowmap-agent && mvn package -q`;
  } catch (_) {
    document.getElementById("setup-flowmap-args").textContent = "Could not load setup info.";
  }
}

// ── Trace Flow Graph ────────────────────────────────────────────────────

async function showTraceGraph(trace) {
  console.log("[FlowMap] showTraceGraph", trace.httpMethod, trace.endpoint,
    "methods:", (trace.methods || []).length);
  S._savedNodes      = S.nodes.slice();
  S._savedLinks      = S.links.slice();
  S._savedEndpointId = S.activeEndpointId;
  S._activeTrace     = trace;
  S.traceMode        = true;
  S._overlayMode     = false;
  S._executedMethods = null;

  document.getElementById("graph-title").textContent =
    `${trace.httpMethod}  ${trace.endpoint}  ·  ${trace.durationMs}ms`;
  document.getElementById("graph-placeholder").style.display = "none";
  document.getElementById("trace-back-btn").style.display   = "";

  closePanel();

  const matchedEp = matchTraceToEndpoint(trace);
  if (matchedEp) {
    await loadStaticOverlay(matchedEp, trace);
  } else {
    showSpanTree(trace);
  }
}

function matchTraceToEndpoint(trace) {
  const method  = trace.httpMethod;
  // Normalize: strip query string, ensure leading slash
  const norm    = p => (p || "").split("?")[0].replace(/^\/*/, "/");
  const path    = norm(trace.endpoint);

  console.log(`[FlowMap] matching  ${method} ${path}  against ${S.endpoints.length} endpoints`);

  const methodMatch = m => m === method || m === "ANY";

  // Exact match (both sides normalized)
  let ep = S.endpoints.find(e => methodMatch(e.httpMethod) && norm(e.path) === path);
  if (ep) { console.log("[FlowMap] exact match →", ep.id); return ep; }

  // Pattern match: {param} in static path → any non-slash segment
  ep = S.endpoints.find(e => {
    if (!methodMatch(e.httpMethod)) return false;
    try {
      const pat = "^" + norm(e.path).replace(/\{[^}]+\}/g, "[^/]+") + "$";
      return new RegExp(pat).test(path);
    } catch (_) { return false; }
  }) || null;

  if (ep) console.log("[FlowMap] pattern match →", ep.id);
  else    console.warn("[FlowMap] NO MATCH for", method, path,
    "| sample static paths:", S.endpoints.slice(0,5).map(e => e.httpMethod + " " + e.path));
  return ep;
}

async function loadStaticOverlay(ep, trace) {
  console.log("[FlowMap] loadStaticOverlay", ep.id, "methods in trace:", (trace.methods||[]).length);
  S._overlayMode     = true;
  S._executedMethods = buildExecutedSet(trace);
  S.activeEndpointId = ep.id;

  document.getElementById("graph-hint").textContent =
    "Static call graph  ·  green = executed  ·  dim = skipped  ·  click green node for live details";

  const svgEl  = document.getElementById("graph-svg");
  const cx     = (svgEl.clientWidth || 900) / 2;
  const cy     = 100;
  const rootId = `${ep.controllerClass}.${ep.handlerMethod}`;

  S.nodes = [
    { id: "__GRAPH_START__", className: "", methodName: "START", type: "start",
      complexity: 0, expanded: true, hasChildren: false, x: cx, y: cy - 80 },
    { id: rootId, className: ep.controllerClass, methodName: ep.handlerMethod,
      type: "controller", complexity: 1, expanded: false, hasChildren: true, x: cx, y: cy },
  ];
  S.links = [
    { source: "__GRAPH_START__", target: rootId, always: true, seq: false, label: "" },
  ];

  restartSimulation();
  await expandAllNodes();
  console.log("[FlowMap] expanded nodes:", S.nodes.length, "links:", S.links.length);
  applyTraceOverlay();
  setTimeout(() => fitGraphToView(700), 200);
}

function buildExecutedSet(trace) {
  // New format: trace.methods[] = [{className, methodName, durationMs, queries:[]}]
  const map = new Map();
  for (const m of (trace.methods || [])) {
    map.set(`${m.className}.${m.methodName}`, m);
    map.set(m.className, m);
  }
  return map;
}

async function expandAllNodes() {
  const seen = new Set();
  for (let round = 0; round < 6 && S.nodes.length < 80; round++) {
    const pending = S.nodes.filter(n =>
      !n.expanded && n.hasChildren && !seen.has(n.id) && n.type !== "repository"
    );
    if (!pending.length) break;
    for (const n of pending) {
      seen.add(n.id);
      await expandNode(n.id);
    }
  }
}

function applyTraceOverlay() {
  const map = S._executedMethods || new Map();
  const executed = S.nodes.filter(n => {
    const key = `${n.className}.${n.methodName}`;
    return n.type === "controller" || map.has(key) || map.has(n.className);
  });
  console.log("[FlowMap] overlay: executed", executed.length, "/", S.nodes.length, "nodes",
    "| trace methods:", (S._activeTrace.methods || []).map(m => m.className + "." + m.methodName));
  for (const node of S.nodes) {
    if (node.type === "controller") {
      node._executed    = true;
      node._execMethod  = { className: node.className, methodName: node.methodName,
                            durationMs: S._activeTrace.durationMs, queries: [] };
      node._execDuration = S._activeTrace.durationMs;
    } else {
      const key    = `${node.className}.${node.methodName}`;
      const method = map.get(key) || map.get(node.className);
      node._execMethod  = method || null;
      node._executed    = !!method;
      node._execDuration = method ? method.durationMs : null;
    }
  }

  // Show response summary in the hint bar (not as a graph node)
  const trace  = S._activeTrace;
  const isErr  = trace.httpStatus >= 400;
  const execCount = S.nodes.filter(n => n._executed).length;
  const statusColor = isErr ? "#ef4444" : "#22c55e";
  document.getElementById("graph-hint").innerHTML =
    `Static call graph &nbsp;·&nbsp; ` +
    `<span style="color:${statusColor};font-weight:600">HTTP ${trace.httpStatus || "?"}</span> ` +
    `in ${trace.durationMs}ms &nbsp;·&nbsp; ` +
    `<span style="color:#22c55e">${execCount} nodes executed</span> ` +
    `<span style="color:#484f58">/ ${S.nodes.length} total</span> &nbsp;·&nbsp; ` +
    `click green node for details`;

  applyLiveLabels();
  reLayout();
  renderGraphElements();
}

// Fallback: no static endpoint matched — show a placeholder
function showSpanTree(trace) {
  S._overlayMode = false;
  S.nodes = [];
  S.links = [];
  restartSimulation();
  document.getElementById("graph-hint").textContent =
    `No static endpoint found for ${trace.httpMethod} ${trace.endpoint}`;
}

function exitTraceMode() {
  S.traceMode        = false;
  S._overlayMode     = false;
  S._executedMethods = null;
  S._activeTrace     = null;
  S.nodes = S._savedNodes || [];
  S.links = S._savedLinks || [];

  const ep = S.endpoints.find(e => e.id === S._savedEndpointId);
  document.getElementById("graph-title").textContent =
    ep ? `${ep.httpMethod}  ${ep.path}` : "Select an endpoint";
  document.getElementById("graph-hint").textContent =
    "click a node to expand · click again to see scenarios";
  document.getElementById("trace-back-btn").style.display = "none";
  if (!S.nodes.length) document.getElementById("graph-placeholder").style.display = "";

  restartSimulation();
  closePanel();
}

// Expand a trace node — reads children from live span data, same pattern as expandNode()
function expandTraceNode(nodeId) {
  const node  = S.nodes.find(n => n.id === nodeId);
  if (!node || node.expanded) return;
  node.expanded = true;

  const spans    = S._activeTrace.spans || [];
  const children = spans.filter(s => s.parentSpanId === nodeId);

  let prevId = nodeId;
  children.forEach((span, i) => {
    const childId  = span.spanId;
    let childNode  = S.nodes.find(n => n.id === childId);
    if (!childNode) {
      const { displayClass, displayMethod, nodeType } = parseSpanName(span);
      childNode = {
        id:          childId,
        className:   displayClass,
        methodName:  displayMethod,
        type:        nodeType,
        complexity:  durationToComplexity(span.durationMs),
        expanded:    false,
        hasChildren: spans.some(s => s.parentSpanId === childId),
        expandedBy:  nodeId,
        _span:       span,
        x: node.x + (Math.random() - 0.5) * 20,
        y: node.y + (i + 1) * 150,
      };
      S.nodes.push(childNode);
    }

    const isSeq  = i > 0;
    const linkKey = `${prevId}-${childId}`;
    if (!S.links.find(l => `${l.source.id||l.source}-${l.target.id||l.target}` === linkKey)) {
      S.links.push({
        source: prevId,
        target: childId,
        always: true,
        seq:    isSeq,
        label:  _spanFlowLabel(span),
      });
    }
    prevId = childId;
  });

  node.hasChildren = children.length > 0;

  reLayout();
  renderGraphElements();
}

function _buildTraceGraph(trace) {
  const spans    = trace.spans || [];
  const spanById = Object.fromEntries(spans.map(s => [s.spanId, s]));
  const svgEl    = document.getElementById("graph-svg");
  const cx       = (svgEl.clientWidth || 900) / 2;

  // BFS depth for strict top-down layout
  const depth = {};
  const roots = spans.filter(s => !s.parentSpanId || !spanById[s.parentSpanId]);
  roots.forEach(r => { depth[r.spanId] = 0; });
  const queue = [...roots];
  while (queue.length) {
    const s = queue.shift();
    spans.filter(c => c.parentSpanId === s.spanId).forEach(c => {
      if (depth[c.spanId] == null) {
        depth[c.spanId] = (depth[s.spanId] || 0) + 1;
        queue.push(c);
      }
    });
  }

  // Group sibling nodes at same depth so we can spread them horizontally
  const byDepth = {};
  spans.forEach(s => {
    const d = depth[s.spanId] || 0;
    (byDepth[d] = byDepth[d] || []).push(s.spanId);
  });
  const xFor = {};
  Object.entries(byDepth).forEach(([d, ids]) => {
    const count   = ids.length;
    const spacing = Math.max(NODE_W + 50, 400 / Math.max(count, 1));
    ids.forEach((id, i) => {
      xFor[id] = cx + (i - (count - 1) / 2) * spacing;
    });
  });

  const nodes = spans.map(span => {
    const { displayClass, displayMethod, nodeType } = parseSpanName(span);
    const d = depth[span.spanId] || 0;
    return {
      id: span.spanId, className: displayClass, methodName: displayMethod,
      type: nodeType, complexity: durationToComplexity(span.durationMs),
      expanded: true, hasChildren: false, _span: span,
      x: xFor[span.spanId] ?? cx,
      y: 80 + d * 160,
    };
  });

  const links = spans
    .filter(s => s.parentSpanId && spanById[s.parentSpanId])
    .map(span => ({
      source: span.parentSpanId,
      target: span.spanId,
      always: true,
      seq:    false,
      label:  _spanFlowLabel(span),
    }));

  return { nodes, links };
}

// What flows INTO this span — shown on the edge label
function _spanFlowLabel(span) {
  const a = span.attributes || {};
  if (a["db.statement"]) {
    const sql = a["db.statement"].replace(/\s+/g, " ").trim();
    // Show just the first clause (SELECT ..., INSERT INTO ..., etc.)
    return trunc(sql, 40);
  }
  if (a["db.operation"]) return a["db.operation"] + (a["db.name"] ? ` → ${a["db.name"]}` : "");
  if (a["http.method"])  return `${a["http.method"]} ${trunc(a["http.route"] || a["http.target"] || "", 28)}`;
  return trunc(span.name.replace(/\s+/g, " "), 40);
}

function parseSpanName(span) {
  const name = span.name || "";
  const attrs = span.attributes || {};

  // HTTP entry span: "GET /api/rest/relationship"
  if (/^(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\s/.test(name)) {
    const [method, ...rest] = name.split(" ");
    return { displayClass: "HTTP " + method, displayMethod: rest.join(" "), nodeType: "controller" };
  }

  // SQL / JDBC span
  if (/^(SELECT|INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|CALL)\b/i.test(name)) {
    const table = attrs["db.sql.table"] || attrs["db.name"] || "";
    return {
      displayClass: table ? `DB · ${table}` : "SQL",
      displayMethod: trunc(name.replace(/\s+/g, " "), 30),
      nodeType: "repository",
    };
  }

  // "ClassName.methodName" or "ClassName#methodName"
  const dotMatch = name.match(/^([A-Z]\w+)[.#](\w+)$/);
  if (dotMatch) {
    const cls = dotMatch[1], method = dotMatch[2];
    const nodeType = cls.endsWith("Repository") ? "repository" : "service";
    return { displayClass: cls, displayMethod: method, nodeType };
  }

  // Spring MVC handler: "ClassName#method(ParamType)"
  const mvcMatch = name.match(/^([A-Z]\w+)#(\w+)/);
  if (mvcMatch) {
    return { displayClass: mvcMatch[1], displayMethod: mvcMatch[2], nodeType: "service" };
  }

  // Fallback
  return { displayClass: trunc(name, 22), displayMethod: "", nodeType: "service" };
}

function durationToComplexity(ms) {
  if (ms > 1000) return 6;
  if (ms > 500)  return 4;
  if (ms > 100)  return 2;
  return 1;
}

// ── Debugger-style span detail ───────────────────────────────────────────

function showSpanDetail(span) {
  if (!span) return;
  const trace = S._activeTrace;
  const spans = trace ? (trace.spans || []) : [];
  const spanById = Object.fromEntries(spans.map(s => [s.spanId, s]));

  const { displayClass, displayMethod, nodeType } = parseSpanName(span);
  const attrs   = span.attributes || {};
  const a       = attrs;

  const panel = document.getElementById("scenario-panel");
  panel.classList.remove("panel-closed");

  // Breadcrumb
  document.getElementById("panel-breadcrumb").innerHTML = trace
    ? `<span class="bc-cur">${escHtml(trace.httpMethod)} ${escHtml(trace.endpoint)}</span>
       <span class="bc-sep"> › </span>
       <span class="bc-cur">${escHtml(displayClass)}${displayMethod ? "." + displayMethod : ""}</span>`
    : `<span class="bc-cur">${escHtml(displayClass)}</span>`;

  // Title
  const typeIcon = nodeType === "repository" ? "🗄" : nodeType === "controller" ? "🌐" : "⚙";
  document.getElementById("panel-method-title").innerHTML = `
    <span style="font-size:14px;margin-right:6px">${typeIcon}</span>
    <span class="panel-class">${escHtml(displayClass)}</span>
    ${displayMethod ? `<span class="panel-dot">.</span><span class="panel-meth">${escHtml(displayMethod)}()</span>` : ""}
    <span style="margin-left:auto;font-size:11px;color:#8b949e">${span.durationMs}ms</span>
  `;

  // Caller (parent span)
  const parent = span.parentSpanId ? spanById[span.parentSpanId] : null;
  const callerHtml = parent
    ? `<div class="dbg-row"><span class="dbg-label">called by</span>
         <span class="dbg-value">${escHtml(parseSpanName(parent).displayClass)}.${escHtml(parseSpanName(parent).displayMethod)}()</span>
       </div>`
    : "";

  // Children (what this span called)
  const children = spans.filter(s => s.parentSpanId === span.spanId);
  const callsHtml = children.length
    ? children.map(c => {
        const { displayClass: cc, displayMethod: cm } = parseSpanName(c);
        return `<div class="dbg-row">
          <span class="dbg-label">→ calls</span>
          <span class="dbg-value">${escHtml(cc)}.${escHtml(cm)}() <span style="color:#484f58">${c.durationMs}ms</span></span>
        </div>`;
      }).join("")
    : "";

  // Input — what was passed into this operation
  const inputLines = [];
  if (a["db.statement"])  inputLines.push({ label: "SQL", value: a["db.statement"], highlight: true });
  if (a["db.operation"])  inputLines.push({ label: "operation", value: a["db.operation"] });
  if (a["db.name"])       inputLines.push({ label: "database", value: a["db.name"] });
  if (a["http.method"])   inputLines.push({ label: "method", value: a["http.method"] });
  if (a["http.route"] || a["http.target"])
                          inputLines.push({ label: "route", value: a["http.route"] || a["http.target"] });
  // Output — what was returned
  const outputLines = [];
  const status = a["http.status_code"] || a["http.response.status_code"];
  if (status)                   outputLines.push({ label: "status", value: `HTTP ${status}` });
  if (a["db.row_count"] != null) outputLines.push({ label: "rows", value: String(a["db.row_count"]) });

  // Remaining attributes
  const knownKeys = new Set(["db.statement","db.operation","db.name","db.row_count","db.system",
    "http.method","http.route","http.target","http.status_code","http.response.status_code"]);
  const metaAttrs = Object.entries(attrs).filter(([k]) => !knownKeys.has(k));

  const renderDbgAttr = ({ label, value, highlight }) => `
    <div class="dbg-attr">
      <span class="dbg-attr-key">${escHtml(label)}</span>
      <pre class="dbg-attr-val${highlight ? " dbg-highlight" : ""}">${escHtml(String(value))}</pre>
    </div>`;

  const renderMeta = ([k, v]) => `
    <div class="dbg-attr">
      <span class="dbg-attr-key">${escHtml(k)}</span>
      <span class="dbg-attr-val">${escHtml(String(v))}</span>
    </div>`;

  document.getElementById("panel-body").innerHTML = `
    <div class="dbg-timing">
      <span class="heat-dot" style="background:${heatColor(durationToComplexity(span.durationMs))}"></span>
      <span>${span.durationMs}ms</span>
    </div>

    ${callerHtml || callsHtml ? `
      <div class="panel-section-title">Call Chain</div>
      <div class="dbg-block">${callerHtml}${callsHtml}</div>
    ` : ""}

    ${inputLines.length ? `
      <div class="panel-section-title">Input</div>
      <div class="dbg-block">${inputLines.map(renderDbgAttr).join("")}</div>
    ` : ""}

    ${outputLines.length ? `
      <div class="panel-section-title">Output</div>
      <div class="dbg-block">${outputLines.map(renderDbgAttr).join("")}</div>
    ` : ""}

    ${metaAttrs.length ? `
      <div class="panel-section-title">Metadata</div>
      <div class="dbg-block">${metaAttrs.map(renderMeta).join("")}</div>
    ` : ""}

    ${!Object.keys(attrs).length ? `
      <div style="color:#484f58;font-size:12px;margin-top:14px">
        No values captured for this span.<br><br>
        <span style="font-size:11px">SQL, HTTP, and JPA details are captured automatically.
        For Java method args/returns add
        <code style="color:#79c0ff">@WithSpan</code> to service methods.</span>
      </div>` : ""}
  `;
}

function _spanOutput(span) {
  const a = span.attributes || {};
  if (a["http.status_code"])          return `HTTP ${a["http.status_code"]}`;
  if (a["http.response.status_code"]) return `HTTP ${a["http.response.status_code"]}`;
  if (a["db.row_count"] != null)      return `${a["db.row_count"]} row(s)`;
  return "";
}

// (fitGraphToView is defined earlier with a richer API.)

// ── Link class / marker helpers ─────────────────────────────────────────────

function _isLinkExecuted(d) {
  if (!S._overlayMode) return false;
  const srcId  = d.source.id || d.source;
  const tgtId  = d.target.id || d.target;
  const srcExe = S.nodes.find(n => n.id === srcId)?._executed;
  const tgtExe = S.nodes.find(n => n.id === tgtId)?._executed;
  return !!(srcExe && tgtExe);
}

function _linkClass(d) {
  const base = d.seq ? "link link-seq" : "link";
  return _isLinkExecuted(d) ? base + " executed" : base;
}

function _linkMarker(d) {
  if (_isLinkExecuted(d)) return "url(#arrow-exec)";
  if (d.seq) return "url(#arrow-seq)";
  return d.always ? "url(#arrow)" : "url(#arrow-cond)";
}

// Attach live arg/return labels from trace data onto matching links
function applyLiveLabels() {
  if (!S._overlayMode || !S._activeTrace) return;
  const map = S._executedMethods || new Map();
  S.links.forEach(l => {
    const tgtId = l.target.id || l.target;
    const tgtNode = S.nodes.find(n => n.id === tgtId);
    if (!tgtNode) return;
    const key = `${tgtNode.className}.${tgtNode.methodName}`;
    const method = map.get(key);
    if (method && method.args && method.args.length) {
      const argStr = method.args.slice(0, 2).map(a => {
        const s = String(a);
        return s.length > 30 ? s.substring(0, 30) + "…" : s;
      }).join(", ");
      l._liveLabel = `(${argStr})`;
    }
  });
}

// ── Method detail panel (overlay mode) ─────────────────────────────────────

function showMethodDetail(method) {
  if (!method) return;
  const trace  = S._activeTrace;
  const panel  = document.getElementById("scenario-panel");
  panel.classList.remove("panel-closed");

  document.getElementById("panel-breadcrumb").innerHTML =
    `<span class="bc-cur">${escHtml(trace.httpMethod)} ${escHtml(trace.endpoint)}</span>
     <span class="bc-sep"> › </span>
     <span class="bc-cur">${escHtml(method.className)}.${escHtml(method.methodName)}</span>`;

  document.getElementById("panel-method-title").innerHTML = `
    <span style="font-size:14px;margin-right:6px">⚙</span>
    <span class="panel-class">${escHtml(method.className)}</span>
    <span class="panel-dot">.</span>
    <span class="panel-meth">${escHtml(method.methodName)}()</span>
    <span style="margin-left:auto;font-size:11px;color:#8b949e">${method.durationMs}ms</span>
  `;

  const queries     = method.queries     || [];
  const args        = method.args        || [];
  const returnValue = ("returnValue" in method) ? method.returnValue : null;
  const exception   = method.exception   || null;
  const error       = method.error       || "";

  let html = `
    <div class="dbg-timing">
      <span class="heat-dot" style="background:${heatColor(durationToComplexity(method.durationMs))}"></span>
      <span>${method.durationMs}ms</span>
      ${exception || error
        ? `<span style="color:#f85149;margin-left:10px">✕ thrown</span>`
        : ""}
    </div>`;

  // Arguments — each item is {name?, value: <any json>}
  if (args.length > 0) {
    html += `<div class="panel-section-title">Arguments</div>
      <div class="jt-root">
        ${args.map((a, i) => renderJtNode(_argValue(a), _argKey(a, i), 0, /*topLevel*/ true)).join("")}
      </div>`;
  }

  // Exception (takes precedence over return value)
  if (exception) {
    html += `<div class="panel-section-title">Exception</div>
      ${renderException(exception)}`;
  } else if (error && !exception) {
    // Legacy: only a string error available
    html += `<div class="panel-section-title">Exception</div>
      <div class="jt-exception">
        <div class="jt-exc-msg">${escHtml(error)}</div>
      </div>`;
  } else if (returnValue !== null && returnValue !== undefined) {
    html += `<div class="panel-section-title">Return Value</div>
      <div class="jt-root">
        ${renderJtNode(returnValue, "", 0, /*topLevel*/ true)}
      </div>`;
  }

  // DB Queries
  if (queries.length) {
    html += `<div class="panel-section-title">DB Queries (${queries.length})</div>
      <div class="dbg-block">
        ${queries.map(q => `
          <div class="dbg-attr">
            <span class="dbg-attr-key">${q.durationMs}ms</span>
            <pre class="dbg-attr-val dbg-highlight">${escHtml(q.sql)}</pre>
          </div>`).join("")}
      </div>`;
  }

  const body = document.getElementById("panel-body");
  body.innerHTML = html;
  wireJtToggles(body);
}

// ── JSON tree renderer (used by Arguments / Return Value panels) ──────────────

function _argKey(a, i) {
  if (a && typeof a === "object" && "name" in a && a.name) return a.name;
  return `arg${i}`;
}
function _argValue(a) {
  if (a && typeof a === "object" && "value" in a) return a.value;
  return a;
}

// Render one node of a JSON value. Returns HTML.
function renderJtNode(value, key, depth, topLevel) {
  if (value === null) return jtScalarRow(key, "null", "jt-null");
  if (value === undefined) return jtScalarRow(key, "undefined", "jt-null");

  const t = typeof value;
  if (t === "string") {
    // Detect agent-emitted placeholders: "<truncated:...>", "<cycle:X>", "<lazy:X>", "<proxy:X>"
    if (/^<[a-z]+:[^>]*>$/i.test(value) || /^<unserializable:/.test(value)) {
      return jtScalarRow(key, escHtml(value), "jt-meta");
    }
    return jtScalarRow(key, `"${escHtml(value)}"`, "jt-str");
  }
  if (t === "number")  return jtScalarRow(key, String(value), "jt-num");
  if (t === "boolean") return jtScalarRow(key, String(value), "jt-bool");
  if (Array.isArray(value)) return jtCollection(value, key, depth, topLevel, /*isArray*/ true);
  if (t === "object")  return jtCollection(value, key, depth, topLevel, /*isArray*/ false);
  return jtScalarRow(key, escHtml(String(value)), "jt-meta");
}

function jtScalarRow(key, valueHtml, cls) {
  const keyHtml = key !== "" && key != null
    ? `<span class="jt-toggle leaf">·</span><span class="jt-key">${escHtml(String(key))}</span>`
    : `<span class="jt-toggle leaf">·</span>`;
  return `<div class="jt-row">${keyHtml}<span class="${cls}">${valueHtml}</span></div>`;
}

function jtCollection(value, key, depth, topLevel, isArray) {
  let entries;
  let typeName = "";
  let truncatedTag = "";

  if (isArray) {
    entries = value.map((v, i) => [String(i), v]);
  } else {
    typeName = value.__type ? String(value.__type) : "";
    if (value.__truncated) truncatedTag = String(value.__truncated);
    entries = Object.entries(value).filter(([k]) => k !== "__type" && k !== "__truncated");
  }

  const openCh  = isArray ? "[" : "{";
  const closeCh = isArray ? "]" : "}";
  const isEmpty = entries.length === 0;

  // Auto-expand: top-level + depth 0 children. Deeper nodes collapse.
  const startExpanded = (depth === 0);
  const id = `jt-${Math.random().toString(36).slice(2, 10)}`;

  const keyHtml = key !== "" && key != null
    ? `<span class="jt-key">${escHtml(String(key))}</span> `
    : "";

  const typeHtml = typeName
    ? `<span class="jt-type">${escHtml(typeName)}</span> `
    : "";

  const countHtml = isEmpty
    ? `<span class="jt-empty">empty</span>`
    : `<span class="jt-count">${entries.length}${truncatedTag ? ` (+${escHtml(truncatedTag)} more)` : ""}</span>`;

  if (isEmpty) {
    return `<div class="jt-row">
      <span class="jt-toggle leaf">·</span>
      ${keyHtml}${typeHtml}<span class="jt-bracket">${openCh}</span> ${countHtml} <span class="jt-bracket">${closeCh}</span>
    </div>`;
  }

  const toggleChar = startExpanded ? "▼" : "▶";
  const hidden = startExpanded ? "" : " style=\"display:none\"";
  const childrenHtml = entries
    .map(([k, v]) => renderJtNode(v, k, depth + 1, false))
    .join("");

  return `
    <div class="jt-row">
      <span class="jt-toggle" data-target="${id}">${toggleChar}</span>
      ${keyHtml}${typeHtml}<span class="jt-bracket">${openCh}</span> ${countHtml} <span class="jt-bracket jt-close-inline">${closeCh}</span>
    </div>
    <div class="jt-children" id="${id}"${hidden}>
      ${childrenHtml}
    </div>`;
}

function wireJtToggles(root) {
  root.querySelectorAll(".jt-toggle:not(.leaf)").forEach(t => {
    t.addEventListener("click", () => {
      const id = t.getAttribute("data-target");
      const el = document.getElementById(id);
      if (!el) return;
      const collapsed = el.style.display === "none";
      el.style.display = collapsed ? "" : "none";
      t.textContent = collapsed ? "▼" : "▶";
    });
  });
}

function renderException(exc) {
  const cls = exc.class || "Exception";
  const msg = exc.message || "";
  const stack = Array.isArray(exc.stack) ? exc.stack : [];
  const cause = exc.cause || null;
  return `<div class="jt-exception">
    <div class="jt-exc-head">✕ ${escHtml(cls)}</div>
    ${msg ? `<div class="jt-exc-msg">${escHtml(msg)}</div>` : ""}
    ${stack.length ? stack.map(s => `<div class="jt-stack-line">at ${escHtml(s)}</div>`).join("") : ""}
    ${cause ? `<div class="jt-stack-line" style="margin-top:6px">caused by: ${escHtml(cause.class || "")}${cause.message ? ": " + escHtml(cause.message) : ""}</div>` : ""}
  </div>`;
}

// ── Node drill-down modal ───────────────────────────────────────────────────

let _drillSim = null;

function openDrillModal(node) {
  const modal = document.getElementById("node-drill-modal");
  modal.classList.remove("hidden");

  document.getElementById("node-drill-title").textContent =
    `${node.className}.${node.methodName}()`;

  // Show live data if available
  const method = S._executedMethods && S._executedMethods.get(`${node.className}.${node.methodName}`);
  const sub = method
    ? `${method.durationMs}ms  ·  ${(method.queries||[]).length} DB queries`
    : (S._overlayMode ? "not executed in this trace" : "static step flow");
  document.getElementById("node-drill-subtitle").textContent = sub;

  // Arguments
  const argsEl = document.getElementById("node-drill-args");
  const args = method && method.args && method.args.length ? method.args : null;
  if (args) {
    argsEl.innerHTML = `<div class="jt-root" style="border:0;padding:0;background:transparent">${
      args.map((a, i) => renderJtNode(_argValue(a), _argKey(a, i), 0, true)).join("")
    }</div>`;
    argsEl.classList.remove("empty");
    wireJtToggles(argsEl);
  } else {
    argsEl.textContent = "—";
    argsEl.classList.add("empty");
  }

  // Return value
  const retEl = document.getElementById("node-drill-return");
  const hasReturn = method && ("returnValue" in method) && method.returnValue !== null && method.returnValue !== undefined;
  if (hasReturn) {
    retEl.innerHTML = `<div class="jt-root" style="border:0;padding:0;background:transparent">${
      renderJtNode(method.returnValue, "", 0, true)
    }</div>`;
    retEl.classList.remove("empty");
    wireJtToggles(retEl);
  } else {
    retEl.textContent = "—";
    retEl.classList.add("empty");
  }

  // Build method step-flow graph inside the modal
  _buildDrillGraph(node);
}

async function _buildDrillGraph(node) {
  const svgEl = document.getElementById("node-drill-svg");
  const gEl   = document.getElementById("node-drill-root");
  d3.select(gEl).selectAll("*").remove();

  if (_drillSim) { _drillSim.stop(); _drillSim = null; }

  const W = svgEl.clientWidth || 860;
  const cx = W / 2;

  let steps = [];
  try {
    const data = await api(`/api/steps/${encodeURIComponent(node.className)}/${encodeURIComponent(node.methodName)}`);
    steps = data.steps || [];
  } catch (_) {}

  const DW = 176;
  const DH = 56;

  // Build nodes: root + START + parsed steps + END
  const dNodes = [];
  const dLinks = [];
  const execMap = S._executedMethods || new Map();

  const rootN = {
    id: "root",
    title: abbr(node.className),
    detail: `${node.methodName}()`,
    type: "root",
    x: cx,
    y: 58,
    _exec: S._overlayMode ? (node._executed || false) : true,
  };
  dNodes.push(rootN);

  const startN = {
    id: "__start__",
    title: "START",
    detail: "method entry",
    type: "start",
    x: cx,
    y: 148,
    _exec: true,
  };
  dNodes.push(startN);
  dLinks.push({ source: "root", target: "__start__", always: true, label: "" });

  let prevId = "__start__";
  steps.forEach((step, i) => {
    const id = `step-${step.index || i + 1}`;
    const key = step.target_class && step.method_called
      ? `${step.target_class}.${step.method_called}`
      : "";
    const exec = key && S._overlayMode ? (execMap.has(key) || execMap.has(step.target_class)) : false;
    const targetLabel = step.target_class && step.method_called
      ? `${abbr(step.target_class)}.${step.method_called}()`
      : "";

    dNodes.push({
      id,
      title: _drillStepTitle(step),
      detail: targetLabel || _shortenDrillText(step.raw || step.kind, 48),
      type: _drillStepType(step),
      step,
      x: cx + (i - Math.max(steps.length - 1, 0) / 2) * (DW + 24),
      y: 262,
      _exec: !!exec,
      _method: execMap.get(key) || null,
      _drillTarget: (step.target_class && step.method_called && !step.is_db) ? {
        className: step.target_class,
        methodName: step.method_called,
        type: step.target_class === node.className ? (node.type || "service") : "service",
        _executed: !!exec,
        _execMethod: execMap.get(key) || null,
      } : null,
    });

    dLinks.push({
      source: prevId,
      target: id,
      always: step.kind !== "if" && step.kind !== "loop",
      label: _drillLinkLabel(step),
    });
    prevId = id;
  });

  const endN = {
    id: "__end__",
    title: steps.length ? "END" : "NO STEPS",
    detail: steps.length ? "method exit" : "parser found no statements",
    type: "end",
    x: cx,
    y: steps.length ? 378 : 262,
    _exec: false,
  };
  dNodes.push(endN);
  dLinks.push({ source: prevId, target: "__end__", always: true, label: steps.length ? "" : "empty" });

  // D3 simulation
  _drillSim = d3.forceSimulation(dNodes)
    .force("link", d3.forceLink(dLinks).id(d => d.id).distance(104).strength(0.9))
    .force("x", d3.forceX(d => {
      if (d.id === "root" || d.id === "__start__" || d.id === "__end__") return cx;
      const idx = dNodes.filter(n => n.step).indexOf(d);
      const count = dNodes.filter(n => n.step).length;
      return cx + (idx - (count-1)/2) * (DW + 20);
    }).strength(0.65))
    .force("y", d3.forceY(d => {
      if (d.id === "root") return 58;
      if (d.id === "__start__") return 148;
      if (d.id === "__end__") return steps.length ? 378 : 262;
      return 262;
    }).strength(0.92))
    .force("charge", d3.forceManyBody().strength(-240))
    .force("collide", d3.forceCollide().radius(() => DW / 2 + 18));

  const g = d3.select(gEl);

  // Zoom
  const zoom = d3.zoom().scaleExtent([0.3, 3]).on("zoom", e => g.attr("transform", e.transform));
  d3.select(svgEl).call(zoom);

  // Links
  const linkSel = g.append("g").selectAll("line")
    .data(dLinks).join("line")
    .attr("stroke", d => {
      const srcExec = dNodes.find(n => n.id === (d.source.id||d.source))?._exec;
      const tgtExec = dNodes.find(n => n.id === (d.target.id||d.target))?._exec;
      return (srcExec && tgtExec) ? "#22c55e" : "#374151";
    })
    .attr("stroke-width", 1.5)
    .attr("stroke-dasharray", d => d.always ? null : "5,4");

  // Edge labels
  const lblSel = g.append("g").selectAll("text")
    .data(dLinks.filter(l => l.label)).join("text")
    .attr("font-size", 9).attr("fill", "#6b7280").attr("text-anchor", "middle")
    .attr("pointer-events", "none").text(d => d.label);

  // Node groups
  const nodeGroups = g.append("g").selectAll("g")
    .data(dNodes).join("g")
    .attr("cursor", d => (d._drillTarget || d._method) ? "pointer" : "default")
    .on("click", (event, d) => {
      event.stopPropagation();
      if (d._drillTarget) {
        openDrillModal(d._drillTarget);
      } else if (d._method) {
        showMethodDetail(d._method);
      }
    });

  nodeGroups.append("rect")
    .attr("x", -DW/2).attr("y", -DH/2)
    .attr("width", DW).attr("height", DH).attr("rx", 5)
    .attr("fill", d => _drillNodeFill(d))
    .attr("stroke", d => _drillNodeStroke(d))
    .attr("stroke-width", 1.5);

  nodeGroups.append("text")
    .attr("text-anchor", "middle").attr("y", -6)
    .attr("font-size", 9).attr("font-weight", "700")
    .attr("fill", d => _drillTitleColor(d))
    .attr("pointer-events", "none")
    .text(d => d.title || "");

  nodeGroups.append("text")
    .attr("text-anchor", "middle").attr("y", 12)
    .attr("font-size", 9).attr("fill", d => _drillDetailColor(d))
    .attr("pointer-events", "none")
    .text(d => d.detail || "");

  nodeGroups.filter(d => d._drillTarget).append("text")
    .attr("text-anchor", "middle").attr("y", 24)
    .attr("font-size", 8)
    .attr("fill", d => d._exec ? "#86efac" : "#58a6ff")
    .attr("pointer-events", "none")
    .text("click to drill");

  _drillSim.on("tick", () => {
    linkSel
      .attr("x1", d => d.source.x).attr("y1", d => d.source.y)
      .attr("x2", d => d.target.x).attr("y2", d => d.target.y);
    lblSel
      .attr("x", d => ((d.source.x||0)+(d.target.x||0))/2)
      .attr("y", d => ((d.source.y||0)+(d.target.y||0))/2);
    nodeGroups.attr("transform", d => `translate(${d.x},${d.y})`);
  });
}

function _drillStepType(step) {
  if (!step) return "process";
  if (step.kind === "if" || step.kind === "loop") return "decision";
  if (step.kind === "throw") return "error";
  if (step.kind === "return") return "return";
  if (step.is_db) return "database";
  if (step.kind === "assign") return "transform";
  if (step.kind === "call") return "call";
  return "process";
}

function _drillStepTitle(step) {
  if (!step) return "STEP";
  if (step.is_db) return "DB";
  const labels = {
    assign: "ASSIGN",
    call: "CALL",
    return: "RETURN",
    if: "DECISION",
    loop: "LOOP",
    throw: "THROW",
    other: "PROCESS",
  };
  return labels[step.kind] || step.kind.toUpperCase();
}

function _drillLinkLabel(step) {
  if (!step) return "";
  if (step.kind === "if" || step.kind === "loop") return "branch";
  if (step.kind === "return") return "output";
  if (step.kind === "throw") return "error";
  const parts = [];
  if (step.var_name) parts.push(`→ ${step.var_name}`);
  if (step.args_summary) parts.push(`(${step.args_summary})`);
  return parts.join(" ");
}

function _drillNodeFill(d) {
  if (d.type === "root") return "#111827";
  if (d.type === "start") return "#0c2a0c";
  if (d.type === "end") return "#1a0e0e";
  if (d.type === "decision") return "#2a1f09";
  if (d.type === "database") return "#10243d";
  if (d.type === "return") return "#0b2b20";
  if (d.type === "error") return "#2b1010";
  if (d.type === "transform") return "#1f1433";
  if (d._exec) return "#052e16";
  return "#0d1117";
}

function _drillNodeStroke(d) {
  if (d.type === "root") return "#4b5563";
  if (d.type === "start") return "#22c55e";
  if (d.type === "end") return "#ef4444";
  if (d.type === "decision") return "#fbbf24";
  if (d.type === "database") return "#60a5fa";
  if (d.type === "return") return "#34d399";
  if (d.type === "error") return "#f87171";
  if (d.type === "transform") return "#a78bfa";
  return d._exec ? "#22c55e" : "#374151";
}

function _drillTitleColor(d) {
  if (d.type === "start") return "#4ade80";
  if (d.type === "end") return "#f87171";
  if (d.type === "decision") return "#fbbf24";
  if (d.type === "database") return "#93c5fd";
  if (d.type === "return") return "#6ee7b7";
  if (d.type === "error") return "#fca5a5";
  if (d.type === "transform") return "#c4b5fd";
  return d._exec ? "#86efac" : "#8b949e";
}

function _drillDetailColor(d) {
  if (d.type === "start" || d.type === "end") return "#c9d1d9";
  if (d._drillTarget) return d._exec ? "#4ade80" : "#79c0ff";
  return d._exec ? "#4ade80" : "#6b7280";
}

function _shortenDrillText(s, n) {
  if (!s) return "";
  const flat = s.replace(/\s+/g, " ").trim();
  return flat.length > n ? flat.slice(0, n - 1) + "…" : flat;
}

function closeDrillModal() {
  document.getElementById("node-drill-modal").classList.add("hidden");
  if (_drillSim) { _drillSim.stop(); _drillSim = null; }
}

// initDrawerResize — removed: the trace drawer was replaced by a full-pane
// Live tab. Flame chart redraws on window resize (registered in boot).
function initDrawerResize() {
  // no-op; retained for back-compat with anything that still calls it.
}
