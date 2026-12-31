"use strict";

document.addEventListener("DOMContentLoaded", () => {
  const canvas = document.getElementById("map-viewer-canvas");
  const ctx = canvas.getContext("2d");
  const statusEl = document.getElementById("map-viewer-status");

  const DEFAULT_BACKGROUND_PATH = window.DEFAULT_MAP_BACKGROUND || "/static/images/Map_Background.png";
  const palette = ["#4dabf7", "#ffd166", "#ff6b6b", "#1dd3b0", "#c084fc", "#ff9f1c", "#8bd3dd", "#c1ff72"];

  let sound = false;
  const state = {
    image: { object: new Image(), loaded: false },
    vertices: new Map(),
    edges: new Map(),
    provinces: new Map(),
    colors: new Map(),
    selected: null,
    mode: "political",
    details: new Map(),
    view: { scale: 1, offset: { x: 0, y: 0 } },
    pan: { active: false, last: { x: 0, y: 0 } },
  };

  const tooltip = document.createElement("div");
  tooltip.className = "context-tooltip-popup";
  tooltip.style.display = "none";
  document.body.appendChild(tooltip);

  const legend = document.querySelector("#military-key");
  const militaryColors = Object.fromEntries([...legend.querySelectorAll("[data-side]")].map(el =>
    [el.dataset.side, getComputedStyle(el).getPropertyValue("--side-color").trim()]));
  const sideNames = {selected:"Selected house", own:"Your house", ally:"Allied", neutral:"Neutral", enemy:"Enemy"};
  tooltip.setAttribute("role", "tooltip");
  tooltip.hidden = true;
  let pointer;
  let hoverTimer = null;
  let hoverProvinceId = null;

  function setStatus(text) {
    statusEl.textContent = text;
    statusEl.hidden = !text;
  }

  function resizeCanvasIfNeeded() {
    const wrapper = canvas.parentElement;
    const desiredWidth = wrapper.clientWidth;
    const desiredHeight = wrapper.clientHeight;
    if (canvas.width !== desiredWidth || canvas.height !== desiredHeight) {
      // Offsets are screen pixels. Preserve the same map center on resize.
      const before = computeImageRect();
      const scale = state.view.scale;
      const center = before.width && framed && sound ? screenToWorld({x:canvas.width/2,y:canvas.height/2}) : null;
      canvas.width = desiredWidth;
      canvas.height = desiredHeight;
      if (center && desiredWidth && desiredHeight) {
        const after = computeImageRect();
        state.view.offset.x = clamp(desiredWidth/2-after.offsetX-center.x*after.width*scale,after.width*(1-scale),0);
        state.view.offset.y = clamp(desiredHeight/2-after.offsetY-center.y*after.height*scale,after.height*(1-scale),0);
      }
    }
  }

  let ocean = new Map();
  let vessels=[], shipBoxes=[], selectedWater=null;
  const inspector=document.getElementById("water-inspector");
  inspector.querySelector("button").onclick=()=>{selectedWater=null;inspector.hidden=true;draw();};
  function waterRows(s) {
    const n=x=>Number(x).toLocaleString(undefined,{maximumFractionDigits:1});
    const rows = [["Fishing richness",s.richness+"%"],["Fish reserves",n(s.food)+" / "+s.maximum],
      ["Regeneration / week","+"+n(s.regen)]];
    if (s.fogged) return rows.concat([["Fishing activity","Out of sight"]]);
    return [...rows,["Last catch","−"+n(s.catch)],
      ["Net rate / week",n(s.regen-s.catch)],["Active fishing boats",s.active||0]];
  }
  function shipRows(b) {
    const port=b.port;
    return [["House",b.owner],["Home port",port],["Destination",b.activity==="Returning"?port:ocean.get(b.target)?.name||port],
      ["Activity",b.activity+(b.blocked?" · Blocked":"")],...(b.kind==="fish"?
        [["Food aboard",Math.round(b.cargo)+" / "+b.capacity],["Assignment",b.manual?"Manual":"Automatic"]]:[["Warships",b.count]])];
  }
  // Map polygons are immutable. Test a cheap world-space box before
  // projecting coast vertices or running point-in-polygon on pointer moves.
  const waterBounds = new WeakMap();
  function waterBox(points) {
    let box = waterBounds.get(points);
    if (!box) {
      box = polygonScreenBounds(points);
      waterBounds.set(points, box);
    }
    return box;
  }
  function containsWater(points, p) {
    const b = waterBox(points);
    return p.x >= b.minX && p.x <= b.maxX && p.y >= b.minY && p.y <= b.maxY &&
      pointInPolygon(p, points);
  }
  function drawOcean(){
    ctx.save();
    ctx.fillStyle=sound?"#275e79":"#244f68";ctx.fillRect(0,0,canvas.width,canvas.height);
    for (const s of ocean.values()){
      ctx.beginPath();
      for(const polygon of [s.polygon,...s.extra_polygons||[]]){
        if (!visible(waterBox(polygon), 3)) continue;
        polygon.forEach((v,i)=>{const p=worldToScreen(v);if(i)ctx.lineTo(p.x,p.y);else ctx.moveTo(p.x,p.y);});
        ctx.closePath();
      }
      ctx.fillStyle=state.mode==="logistics"?("hsl(207 58% "+(79-.55*s.richness)+"%)"):sound?(s.home?"#438c98":"#2b657f"):s.home?"#31677e":"#295b74";
      ctx.fill();
      ctx.lineWidth=s.id===selectedWater?2:1;
      ctx.strokeStyle=s.id===selectedWater?"#ffe299":s.id===hoverProvinceId?"#b0edea":sound?"#c9f5f112":"#a0d8df38";
      ctx.stroke();
    }
    for (const line of state.islets || []) {
      ctx.beginPath();
      line.forEach((v,i)=>{
        const p=worldToScreen(v);
        if (i) ctx.lineTo(p.x,p.y); else ctx.moveTo(p.x,p.y);
      });
      ctx.closePath();
      ctx.fillStyle="#9fa582";
      ctx.strokeStyle="#203c43";
      ctx.lineWidth=1;
      ctx.fill();
      ctx.stroke();
    }
    ctx.restore();
  }
  function drawFleet(){
    shipBoxes=[];
    const offsets=new Map(), counts=new Map();
    for (const b of vessels) {
      const id=ocean.has(b.position)?b.position:b.bay;
      counts.set(id,(counts.get(id)||0)+1);
    }
    for (const b of vessels) {
      const water=ocean.get(b.position);
      const node=water||ocean.get(b.bay);
      if(!node)continue;
      const pt=worldToScreen(node.point);
      const i=offsets.get(node.id)||0;
      offsets.set(node.id,i+1);
      const count=counts.get(node.id), cols=Math.ceil(Math.sqrt(count));
      const row=Math.floor(i/cols), width=Math.min(cols,count-row*cols);
      const x=pt.x+(i%cols-(width-1)/2)*18;
      const y=pt.y+(row-(Math.ceil(count/cols)-1)/2)*18;
      const war=b.kind==="war";
      ctx.save();ctx.translate(x,y);
      ctx.fillStyle=war?"#9c3540":"#9e6334";ctx.strokeStyle="#11222f";ctx.lineWidth=1.3;
      ctx.beginPath();ctx.moveTo(-9,1);ctx.lineTo(9,1);ctx.lineTo(5,6);ctx.lineTo(-5,6);ctx.closePath();ctx.fill();ctx.stroke();
      ctx.fillStyle=war?"#ffa178":"#fff0c8";ctx.beginPath();ctx.moveTo(-3,-10);ctx.lineTo(-3,1);ctx.lineTo(6,0);ctx.closePath();ctx.fill();ctx.stroke();
      if(b.blockade){ctx.font="bold 11px Segoe UI";ctx.textAlign="center";ctx.lineWidth=3;ctx.strokeText("Blockading",0,18);ctx.fillText("Blockading",0,18);}
      ctx.restore();
      shipBoxes.push({x,y,b});
    }
  }
  function waterHit(world) {
    const p=worldToScreen(world);
    const hit=shipBoxes.find(box=>Math.abs(box.x-p.x)<9&&Math.abs(box.y-p.y)<10);
    if(hit)return hit.b;
    for(const s of ocean.values()) if(containsWater(s.polygon,world)||s.extra_polygons?.some(p=>containsWater(p,world)))return s;
  }
  function showWater(){
    const s=ocean.get(selectedWater);
    inspector.hidden=!s;
    if(!s)return;
    inspector.querySelector("strong").textContent=s.name;
    const body=inspector.querySelector("div");
    body.replaceChildren();
    for(const [label,value] of waterRows(s)){
      const row=document.createElement("div");
      row.textContent=label+" · "+value;
      body.append(row);
    }
    if(s.homes.length){
      const towns=document.createElement("small");
      towns.textContent="Coastal towns · "+s.homes.map(pid=>state.details.get(pid)?.name||pid).join(", ");
      body.append(towns);
    }
    const numbers=new Map();
    for(const b of vessels.filter(b=>b.own)){
      numbers.set(b.home,(numbers.get(b.home)||0)+1);
      const button=document.createElement("button");
      button.textContent=(b.kind==="fish"?"Fishing boat "+numbers.get(b.home):"Fleet")+" · "+b.port+" · "+b.activity;
      button.onclick=()=>document.dispatchEvent(new CustomEvent("low:vessel",{detail:{...b,assign:s.id}}));
      body.append(button);
    }
  }

  let frameRect;
  function computeImageRect() {
    if (frameRect) return frameRect;
    const imgRatio = state.aspect || (state.image.loaded ? state.image.object.naturalWidth / state.image.object.naturalHeight : 1);

    const width = Math.min(canvas.width, Math.max(1, canvas.height - 56) * imgRatio) / (ocean.size && !sound ? 1.25 : 1);
    const height = width / imgRatio;
    return {
      width,
      height,
      offsetX: (canvas.width - width) / 2,
      offsetY: (canvas.height - height) / 2 - 24,
    };
  }

  function worldToScreen(pt) {
    const rect = computeImageRect();
    return {
      x: rect.offsetX + state.view.offset.x + pt.x * rect.width * state.view.scale,
      y: rect.offsetY + state.view.offset.y + pt.y * rect.height * state.view.scale,
    };
  }

  function screenToWorld(px) {
    const rect = computeImageRect();
    return {
      x: (px.x - rect.offsetX - state.view.offset.x) / (rect.width * state.view.scale),
      y: (px.y - rect.offsetY - state.view.offset.y) / (rect.height * state.view.scale),
    };
  }

  function polygonCentroid(points) {
    if (!points.length) return { x: 0, y: 0 };
    let area = 0;
    let cx = 0;
    let cy = 0;
    const n = points.length;
    for (let i = 0; i < n; i += 1) {
      const p1 = points[i];
      const p2 = points[(i + 1) % n];
      const cross = p1.x * p2.y - p2.x * p1.y;
      area += cross;
      cx += (p1.x + p2.x) * cross;
      cy += (p1.y + p2.y) * cross;
    }
    area *= 0.5;
    if (area === 0) return points[0];
    cx /= 6 * area;
    cy /= 6 * area;
    return { x: cx, y: cy };
  }

  function pointInPolygon(point, verts) {
    let inside = false;
    for (let i = 0, j = verts.length - 1; i < verts.length; j = i, i += 1) {
      const xi = verts[i].x;
      const yi = verts[i].y;
      const xj = verts[j].x;
      const yj = verts[j].y;
      const intersect = yi > point.y !== yj > point.y && point.x < ((xj - xi) * (point.y - yi)) / (yj - yi) + xi;
      if (intersect) inside = !inside;
    }
    return inside;
  }

  function polygonArea(points) {
    let area = 0;
    const n = points.length;
    for (let i = 0; i < n; i += 1) {
      const p1 = points[i];
      const p2 = points[(i + 1) % n];
      area += p1.x * p2.y - p2.x * p1.y;
    }
    return area * 0.5;
  }

  function findProvinceAt(worldPoint) {
    let best = null;
    let bestArea = Infinity;
    for (const province of state.provinces.values()) {
      const loop = province.loop ||= buildProvinceLoop(province.edgeIds);
      if (!loop.points.length || !loop.closed) continue;
      const box = loop.bounds ||= polygonScreenBounds(loop.points);
      if (worldPoint.x < box.minX || worldPoint.x > box.maxX || worldPoint.y < box.minY || worldPoint.y > box.maxY) continue;
      if (!pointInPolygon(worldPoint, loop.points)) continue;
      const area = loop.area ??= Math.abs(polygonArea(loop.points));
      if (area > 0 && area < bestArea) {
        best = province;
        bestArea = area;
      }
    }
    return best;
  }

  function pointToPolygonDist(point, polygon) {
    let inside = false;
    let minDistSq = Infinity;
    for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i, i += 1) {
      const a = polygon[i];
      const b = polygon[j];
      const ax = a.x;
      const ay = a.y;
      const bx = b.x;
      const by = b.y;
      const intersects = ay > point.y !== by > point.y && point.x < ((bx - ax) * (point.y - ay)) / (by - ay) + ax;
      if (intersects) inside = !inside;

      const dx = bx - ax;
      const dy = by - ay;
      const t = clamp(((point.x - ax) * dx + (point.y - ay) * dy) / (dx * dx + dy * dy || 1), 0, 1);
      const projX = ax + t * dx;
      const projY = ay + t * dy;
      const distSq = (point.x - projX) * (point.x - projX) + (point.y - projY) * (point.y - projY);
      if (distSq < minDistSq) minDistSq = distSq;
    }
    const dist = Math.sqrt(minDistSq);
    return inside ? dist : -dist;
  }

  function polygonLabelPoint(points) {
    if (!points.length) return { x: 0, y: 0 };
    let minX = points[0].x;
    let minY = points[0].y;
    let maxX = points[0].x;
    let maxY = points[0].y;
    for (let i = 1; i < points.length; i += 1) {
      const p = points[i];
      minX = Math.min(minX, p.x);
      minY = Math.min(minY, p.y);
      maxX = Math.max(maxX, p.x);
      maxY = Math.max(maxY, p.y);
    }
    const width = maxX - minX;
    const height = maxY - minY;
    if (width === 0 && height === 0) return { x: minX, y: minY };

    const precision = Math.max(1e-4, Math.min(width, height) / 200);
    const cellSize = Math.min(width, height);
    if (cellSize === 0) return polygonCentroid(points);
    let h = cellSize / 2;

    const cellQueue = [];
    const pushCell = (cell) => {
      cellQueue.push(cell);
      let idx = cellQueue.length - 1;
      while (idx > 0) {
        const parent = Math.floor((idx - 1) / 2);
        if (cellQueue[parent].max >= cellQueue[idx].max) break;
        [cellQueue[parent], cellQueue[idx]] = [cellQueue[idx], cellQueue[parent]];
        idx = parent;
      }
    };
    const popCell = () => {
      if (!cellQueue.length) return null;
      const top = cellQueue[0];
      const last = cellQueue.pop();
      if (cellQueue.length) {
        cellQueue[0] = last;
        let idx = 0;
        while (true) {
          const left = idx * 2 + 1;
          const right = idx * 2 + 2;
          let largest = idx;
          if (left < cellQueue.length && cellQueue[left].max > cellQueue[largest].max) largest = left;
          if (right < cellQueue.length && cellQueue[right].max > cellQueue[largest].max) largest = right;
          if (largest === idx) break;
          [cellQueue[idx], cellQueue[largest]] = [cellQueue[largest], cellQueue[idx]];
          idx = largest;
        }
      }
      return top;
    };

    const makeCell = (x, y, half) => {
      const center = { x: x + half, y: y + half };
      const d = pointToPolygonDist(center, points);
      return { x: center.x, y: center.y, h: half, d, max: d + half * Math.SQRT2 };
    };
    const makeCellAt = (x, y, half) => {
      const d = pointToPolygonDist({ x, y }, points);
      return { x, y, h: half, d, max: d + half * Math.SQRT2 };
    };

    for (let x = minX; x < maxX; x += cellSize) {
      for (let y = minY; y < maxY; y += cellSize) {
        pushCell(makeCell(x, y, h));
      }
    }

    const centroid = polygonCentroid(points);
    let bestCell = makeCellAt(centroid.x, centroid.y, 0);
    const bboxCell = makeCellAt(minX + width / 2, minY + height / 2, 0);
    if (bboxCell.d > bestCell.d) bestCell = bboxCell;
    if (bestCell.d < 0) {
      const fallback = points[0];
      bestCell = makeCellAt(fallback.x, fallback.y, 0);
    }

    while (cellQueue.length) {
      const cell = popCell();
      if (!cell) break;
      if (cell.d > bestCell.d) bestCell = cell;
      if (cell.max - bestCell.d <= precision) continue;
      h = cell.h / 2;
      pushCell(makeCell(cell.x - h, cell.y - h, h));
      pushCell(makeCell(cell.x + h, cell.y - h, h));
      pushCell(makeCell(cell.x - h, cell.y + h, h));
      pushCell(makeCell(cell.x + h, cell.y + h, h));
    }

    return { x: bestCell.x, y: bestCell.y };
  }

  function polygonScreenBounds(points) {
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    points.forEach((p) => {
      minX = Math.min(minX, p.x);
      minY = Math.min(minY, p.y);
      maxX = Math.max(maxX, p.x);
      maxY = Math.max(maxY, p.y);
    });
    return { minX, minY, maxX, maxY };
  }

  function clamp(val, min, max) {
    return Math.min(Math.max(val, min), max);
  }

  function buildProvinceLoop(edgeIds) {
    const edges = edgeIds
      .map((id) => state.edges.get(id))
      .filter(Boolean)
      .map((edge) => edge.vertexIds);
    if (!edges.length) return { closed: false, points: [] };

    const remaining = edgeIds.map((id, idx) => ({ id, verts: edges[idx] }));
    const used = new Set();
    let path = remaining[0].verts.slice();
    used.add(remaining[0].id);

    let iterations = 0;
    while (used.size < remaining.length && iterations < remaining.length * 3) {
      iterations += 1;
      let progress = false;
      for (const item of remaining) {
        if (used.has(item.id)) continue;
        const verts = item.verts;
        const first = verts[0];
        const last = verts[verts.length - 1];
        const pathStart = path[0];
        const pathEnd = path[path.length - 1];

        if (first === pathEnd) {
          path = path.concat(verts.slice(1));
          used.add(item.id);
          progress = true;
          break;
        }
        if (last === pathEnd) {
          path = path.concat(verts.slice(0, -1).reverse());
          used.add(item.id);
          progress = true;
          break;
        }
        if (last === pathStart) {
          path = verts.slice(0, -1).concat(path);
          used.add(item.id);
          progress = true;
          break;
        }
        if (first === pathStart) {
          path = verts.slice(1).reverse().concat(path);
          used.add(item.id);
          progress = true;
          break;
        }
      }
      if (!progress) break;
    }

    if (path.length < 3 || path[0] !== path[path.length - 1]) return { closed: false, points: [] };
    const uniquePath = path.slice(0, -1);
    const points = uniquePath.map((vid) => state.vertices.get(vid)).filter(Boolean);
    return { closed: true, points };
  }

  function drawBackground() {
    if (!state.image.loaded) return;
    const rect = computeImageRect();
    ctx.drawImage(
      state.image.object,
      rect.offsetX + state.view.offset.x,
      rect.offsetY + state.view.offset.y,
      rect.width * state.view.scale,
      rect.height * state.view.scale
    );
  }

  // The hall and two cottages form a village. Each housing upgrade adds a roof.
  const townLots = [[0,0],[-10,4],[10,4],[-5,9],[6,10],[-16,-2],[16,-2],
                    [-20,8],[21,8],[-9,-6],[9,-6],[0,-8]];
  // Draw the back half before the houses, then the gate and curtain wall.
  function drawWalls(ctx, radius, level, front) {
    const wood = level === 1;
    const h = wood ? 4 : level === 2 ? 5 : 6;
    const base = wood ? "#a46334" : level === 2 ? "#a4a6a1" : "#ccd0cb";
    const light = wood ? "#f2bb72" : "#fff1cf";
    const edge = wood ? "#422716" : "#29333c";
    const half = radius * .68;
    const points = front ? [[-radius,1],[-half,11],[half,11],[radius,1]]
                         : [[-radius,1],[-half,-9],[half,-9],[radius,1]];
    ctx.save();
    ctx.strokeStyle = edge;
    ctx.lineWidth = 1;
    for (let i=1; i<points.length; i++) {
      const [x,y] = points[i-1], [u,v] = points[i];
      const n = Math.round(Math.hypot(u-x,v-y)/(wood ? 2.3 : 4));
      ctx.fillStyle = base;
      ctx.beginPath();
      ctx.moveTo(x,y);
      ctx.lineTo(u,v);
      ctx.lineTo(u,v-h);
      ctx.lineTo(x,y-h);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
      for (let j=0; j<n; j++) {
        const t = (j+.5)/n, px=x+(u-x)*t, py=y+(v-y)*t;
        ctx.fillStyle = edge;
        ctx.fillRect(px-1.2,py-h-2,2.4,wood ? h+2 : 2.7);
        ctx.fillStyle = light;
        ctx.fillRect(px-.7,py-h-1.5,1.4,wood ? h : 1.6);
      }
    }
    if (!wood) {
      for (const side of [-1,1]) {
        const x = side * (front ? half : radius), y = front ? 11 : 1;
        const height = level === 3 ? 14 : 9;
        ctx.fillStyle = base;
        ctx.fillRect(x-3,y-height,6,height);
        ctx.strokeRect(x-3,y-height,6,height);
        ctx.fillStyle = edge;
        ctx.fillRect(x-.7,y-height+3,1.4,3);
        ctx.fillRect(x-4,y-height-1,8,2);
        if (level === 3) {
          ctx.beginPath();
          ctx.moveTo(x-4,y-height);
          ctx.lineTo(x,y-height-6);
          ctx.lineTo(x+4,y-height);
          ctx.closePath();
          ctx.fillStyle = "#963f32";
          ctx.fill();
          ctx.stroke();
        }
      }
    }
    if (front) {
      ctx.fillStyle = edge;
      ctx.beginPath();
      ctx.arc(0,9,3,Math.PI,2*Math.PI);
      ctx.lineTo(3,12);
      ctx.lineTo(-3,12);
      ctx.fill();
      ctx.fillStyle = "#bf894c";
      ctx.fillRect(-1.7,8,3.4,4);
    }
    ctx.restore();
  }

  // Housing, walls and the royal roof are identical across towns at the same tier.
  const villages = new Map();
  function drawTown(x, y, tier, scale, royal, walls) {
    if (!zoomTimer) {
      ctx.save();
      ctx.translate(x,y);
      ctx.scale(scale,scale);
      paintVillage(ctx,tier,royal,walls);
      ctx.restore();
      return;
    }
    const key = [tier, +!!royal, walls].join("/");
    let sprite = villages.get(key);
    if (!sprite) {
      sprite = document.createElement("canvas");
      sprite.width = 144;
      sprite.height = 96;
      const brush = sprite.getContext("2d");
      brush.translate(72,56);
      brush.scale(2,2);
      paintVillage(brush,tier,royal,walls);
      villages.set(key,sprite);
    }
    ctx.drawImage(sprite,x-36*scale,y-28*scale,72*scale,48*scale);
  }
  function paintVillage(ctx,tier,royal,walls) {
    ctx.save();
    ctx.lineJoin = "round";
    ctx.lineWidth = 1.15;
    ctx.strokeStyle = "#402d23";
    const lots = townLots.slice(0, tier ? tier + 2 : 1);
    ctx.fillStyle = "#39261745";
    ctx.beginPath();
    ctx.ellipse(1,6,Math.max(...lots.map(([x]) => Math.abs(x)))+7,7,0,0,2*Math.PI);
    ctx.fill();
    const radius = Math.max(17, ...lots.map(([x]) => Math.abs(x)+7));
    if (walls) drawWalls(ctx, radius, walls, false);
    for (const [dx,dy] of lots.sort((a,b) => a[1]-b[1])) {
      const hall = !dx && !dy;
      const h = hall ? 12 : 7;
      ctx.save();
      ctx.translate(dx,dy);
      ctx.fillStyle = hall ? "#ffdfa3" : "#f0ce91";
      ctx.fillRect(-4,-h,9,h);
      ctx.strokeRect(-4,-h,9,h);
      ctx.fillStyle = "#ac794b";
      ctx.fillRect(2,-h,2,h);
      ctx.fillStyle = "#49362a";
      ctx.fillRect(-2,-4,2.5,4);
      ctx.fillRect(2,-6,1.5,2);
      ctx.beginPath();
      ctx.moveTo(-6,-h+1);
      ctx.lineTo(0,-h-(hall ? 7 : 5));
      ctx.lineTo(6,-h+1);
      ctx.closePath();
      ctx.fillStyle = hall ? (royal ? "#285878" : "#784137") : dx < 0 ? "#b95434" : "#d17b3f";
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    }
    if (walls) drawWalls(ctx, radius, walls, true);
    ctx.restore();
  }

  // Settlement standards are painted on the map. Only army flags take clicks.
  const crestImages = new Map();
  const standard = new Path2D("M-8 -8 H8 V2 Q8 7 0 11 Q-8 7 -8 2 Z");
  function drawStandard(data, x, y, scale) {
    const url = data.house_crest_url;
    let crest = crestImages.get(url);
    if (!crest && url?.startsWith("/desktop/crests/")) {
      crest = new Image();
      crest.onload = draw;
      crestImages.set(url, crest);
      crest.src = url;
    }
    ctx.save();
    ctx.translate(x, y);
    ctx.scale(scale,scale);
    ctx.lineJoin = "round";
    ctx.lineWidth = 3;
    ctx.strokeStyle = "#19232c";
    ctx.stroke(standard);
    ctx.fillStyle = data.house_color || "#586772";
    ctx.fill(standard);
    if (crest?.naturalWidth) {
      ctx.save();
      ctx.clip(standard);
      ctx.drawImage(crest,-8,-8,16,19);
      ctx.restore();
    } else {
      const initial = data.house[0].toUpperCase();
      ctx.font = "bold 13px Georgia";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.lineWidth = 2;
      ctx.strokeText(initial,0,0);
      ctx.fillStyle = "#fff7dd";
      ctx.fillText(initial,0,0);
    }
    ctx.strokeStyle = "#ffebbb";
    ctx.lineWidth = 1;
    ctx.stroke(standard);
    ctx.restore();
  }

  const metricBoxes = new Map();
  let hoverMetric;
  function drawMetrics(data, center, width, compact) {
    const values = [(data.population || 0).toLocaleString(), Number(data.prosperity || 0).toFixed(1), String(data.stability ?? "–")];
    const height = compact ? 26 : 22;
    const w = compact ? Math.min(63,width*.9) : 138;
    if (w < 39) return;
    const x = center.x-w/2, y = center.y;
    ctx.fillStyle = "#102431ef";
    ctx.beginPath(); ctx.roundRect(x,y,w,height,4); ctx.fill();
    ctx.font = compact ? "600 10px Segoe UI" : "600 12px Segoe UI";
    const boxes = [];
    values.forEach((value,i) => {
      const bw = compact ? (i ? w/2 : w) : w/3;
      const bh = compact ? height/2 : height;
      const bx = x + (compact ? (i === 2 ? bw : 0) : bw*i);
      const by = y + (compact && i ? bh : 0);
      boxes.push({x:bx,y:by,w:bw,h:bh});
      ctx.fillStyle = ["#faf5e9","#ffda8c","#99ead8"][i];
      ctx.fillText(value, bx+bw/2, by+bh/2, bw-3);
    });
    metricBoxes.set(data.id, boxes);
  }

  // The base shows the original owner's alignment. The stripes use the occupier's banner.
  const occupationPatterns = new Map();
  function occupationPattern(color) {
    if (!occupationPatterns.has(color)) {
      const tile = document.createElement("canvas");
      tile.width = tile.height = 18;
      const brush = tile.getContext("2d");
      for (const x of [0, 18, 36]) {
        brush.moveTo(x - 20, 20);
        brush.lineTo(x + 2, -2);
      }
      brush.strokeStyle = "#18232d99";
      brush.lineWidth = 7;
      brush.stroke();
      brush.strokeStyle = color;
      brush.lineWidth = 5;
      brush.stroke();
      occupationPatterns.set(color, ctx.createPattern(tile, "repeat"));
    }
    return occupationPatterns.get(color);
  }

  // Small relief engravings are seeded from the province id, so they stay put when panning.
  const fir = new Path2D("M0 -13 L-4 -6 L-2 -6 L-6 -1 L-1 -2 V1 H1 V-2 L6 -1 L2 -6 L4 -6 Z");
  const peak = new Path2D("M-12 0 L-5 -8 L-3 -9 L0 -16 L4 -10 L5 -7 L12 0 L3 -2 L1 0 L-4 -2 Z");
  const snow = new Path2D("M-5 -8 L-3 -9 L0 -16 L4 -10 L5 -7 L1 -10 L0 -7 L-2 -10 Z");
  const shadowSlope = new Path2D("M0 -15 L4 -10 L5 -7 L11 -1 L3 -3 L0 -6 Z");
  const needles = new Path2D("M0 -12 L-3 -7 L-1 -7 L-5 -2 L0 -4 Z");
  const grass = new Path2D("M-3 -3 L0 0 V-4 M2 -1 L4 -3");
  const ridge = new Path2D("M-10 0 Q-2 -13 9 -1 Q-3 -5 -10 0Z");
  const terrainPalette = {
    Plains: "#dbc17f", Grassland: "#a8c774", Forest: "#81a076",
    Hills: "#b9af78", Mountains: "#a2a5a1", Sea: "#2b657f"
  };

  // Cache transparent artwork only. Ownership, road completion and selection
  // can change without replanting trees or rearranging a settlement's fields.
  const landscapes = new Map();
  let landscapePixels = 0;
  function terrainArt(province, kind, layout, scale) {
    const {pts,x,y,roads,width}=layout;
    // Keep overview tiles small enough to hold a whole viewport in cache.
    // Both resolutions paint exactly the same stored features.
    const overview=scale<.48;
    const key=overview ? layout : province;
    const cached = landscapes.get(key);
    if (cached) {
      landscapes.delete(key);
      if (cached.layout === layout && cached.kind === kind) {
        landscapes.set(key, cached);
        return cached;
      }
      landscapePixels -= cached.pixels;
    }
    const bounds = polygonScreenBounds(pts);
    const image = document.createElement("canvas");
    const w = Math.ceil(bounds.maxX-bounds.minX), h = Math.ceil(bounds.maxY-bounds.minY);
    if (w*h > 4000000 || !w || !h) return null;
    image.width = overview ? Math.ceil(w*.4) : w;
    image.height = overview ? Math.ceil(h*.4) : h;
    const tile = {image, kind, layout, w,h,pixels:image.width*image.height, dx:bounds.minX-x, dy:bounds.minY-y};
    const ctx = image.getContext("2d");
    const paths = new Path2D();
    paths.addPath(roads,new DOMMatrix().translate(-bounds.minX,-bounds.minY));
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    let seed = Array.from(province.id).reduce((a,b)=>a*31%2147483647+b.charCodeAt(0),3);
    function r() { seed=seed*16807%2147483647; return seed/2147483647; }
    function draw(d,f,s,w=1){let p=typeof d=='string'?new Path2D(d):d;if(f){ctx.fillStyle=f;ctx.fill(p)}if(s){ctx.lineWidth=w;ctx.strokeStyle=s;ctx.stroke(p)}return p}
    function oval(x,y,a,b,c){ctx.fillStyle=c;ctx.beginPath();ctx.ellipse(x,y,a,b,0,0,7);ctx.fill()}
    function at(x,y,z,fn){ctx.save();ctx.translate(x,y);ctx.scale(z,z);fn();ctx.restore()}
    function pine(x,y,z){at(x,y,z,()=>{
    oval(3,1,9,2.6,'#172b2852');draw('M-1 1L-1 -7H2V1Z','#593e29','#34342a');
    let d='M0 -29L-6 -17H-3L-8 -10H-4L-10 -3Q1 0 10 -3L5 -10H8L3 -17H6Z';
    draw(d,r()>.4?'#305844':'#426444','#243e32',1.3);draw('M0 -28L-5 -17L-1 -19L-7 -10L-2 -12L-8 -4L-2 -6Z',r()>.5?'#91aa59':'#739557');
    draw('M-4 -10L0 -12L5 -10M-3 -17L1 -18L4 -17',null,'#1e4535')})}
    function oak(x,y,z){at(x,y,z,()=>{oval(4,0,13,3,'#46391842');draw('M0 0V-12',null,'#554128',3);draw('M-8 -7Q-17 -12 -10 -18Q-10 -23 -5 -22Q2 -31 8 -22Q15 -21 12 -14Q17 -7 6 -6Q0 -3 -8 -7Z','#536c36','#3d4d2a',1.3);oval(-4,-17,7,5,'#93a640');oval(2,-21,5,4,'#bbbd5c');oval(5,-13,5,4,'#899e42')})}
    function hill(x,y,z){at(x,y,z,()=>{
    draw('M-45 0Q-28 -4 -17 -17Q-2 -34 14 -16Q31 -1 44 0Q14 10 -45 0','#87844c');
    draw('M-43 0Q-30 -5 -17 -17Q-2 -34 8 -20Q-3 -21 -11 -8Z','#e0ca83');
    draw('M-46 0Q-31 -4 -17 -17Q-2 -34 14 -16Q31 -1 44 0',null,'#695c39',1.4);
    for(let i=0;i<6;i++)draw('M'+(i*4)+' '+(-19+2*i)+'l7 10',null,'#514b336e',1.3)})}
    function peak(x,y,z){at(x,y,z,()=>{
    draw('M-48 0L-32 -22L-25 -27L-8 -62L0 -73L12 -53L17 -50L29 -23L38 -17L48 0L9 6Z','#777776','#41474b',1.6);
    draw('M-47 -1L-31 -22L-24 -26L-8 -61L0 -71L-9 -28L-17 -22L-24 -5Z','#c2bdae');
    draw('M0 -71L11 -51L16 -49L29 -22L37 -16L46 0L21 -8L8 -25L12 -21L-2 -42Z','#485460');
    draw('M-17 -40L-8 -62L0 -73L12 -53L17 -50L23 -34L9 -45L9 -36L-1 -52L-6 -38L-7 -47L-22 -29Z','#efeee1');
    draw('M0 -72L11 -52L17 -49L22 -36L7 -49L6 -44L0 -57Z','#b6cdd8');
    draw('M-35 -5L-13 -30L-15 -19L-25 -8M-10 -3L-2 -25L-1 -17L4 -10M18 -17L31 -5',null,'#505455',1.5)})}
    function field(u,v){at(u,v,1,()=>{ctx.rotate(-.17);draw("M-15 -9H14L16 9H-14Z",['#e4ba61','#dca553','#edcc76','#bb973e'][Math.floor(r()*4)],'#97763c',.85);for(let i=-12;i<14;i+=4)draw("M"+i+" -8l1 16",null,"#fff2b079",1);draw("M-13 11h28",null,"#828238",2)})}
    function tuft(u,v,z){at(u,v,z,()=>{draw("M-4 -5L0 0L2 -7M2 0L6 -4",null,"#668438",1.3);if(r()>.45)oval(-4,-4,1.8,1.6,r()>.5?"#fff1bf":"#efbc4c")})}
    // Keep coordinates and the paint seed even if the bitmap is evicted.
    // No pan, zoom or construction state participates in placement.
    const painters={field,tuft,pine,oak,hill,peak};
    if (!layout.features || layout.kind!==kind) {
      const items=[];
      const step = {Plains:36,Grassland:18,Forest:18,Hills:42,Mountains:49}[kind];
      const density = kind==="Forest" || kind==="Grassland" ? layout.vegetation :
                      kind==="Mountains" || kind==="Hills" ? layout.rockiness : 50;
      const spacing=step*clamp(1+(50-density)*.003,.9,1.13);
      function free(u,v,rx,ry) {
        if (Math.abs(u+tile.dx+10)<rx+54 && Math.abs(v+tile.dy-10)<ry+36) return false;
        if (pointToPolygonDist({x:u+bounds.minX,y:v+bounds.minY},pts)<Math.min(rx,ry)*.8) return false;
        // A circle enclosing the entire sprite keeps its edges off future roads.
        ctx.lineWidth=width+8+2*Math.hypot(rx,ry);
        return !ctx.isPointInStroke(paths,u,v);
      }
      for(let j=0;j*spacing*.8<h;j++) for(let i=0;i*spacing<w;i++){
        const u=spacing*(i+.62*r()),v=spacing*(j*.8+.64*r()),z=.68+r()*.36;
        if(kind==="Plains" && free(u,v,18,15)) items.push([u,v,1,"field"]);
        else if(kind==="Grassland" && free(u,v-3,7,6)) {
          items.push([u,v,z,r()>.92 && free(u,v-12,18,16)?"oak":"tuft"]);
        } else if(kind==="Forest" && free(u,v-13*z,13*z,17*z) && r()>.09) items.push([u,v,z,"pine"]);
        else if(kind==="Hills" && free(u,v+3,34*z,13*z)) items.push([u,v+10,z*.7,"hill"]);
        else if(kind==="Mountains" && free(u,v+19-19*z,29*z,24*z)) items.push([u,v+19,.58*z,"peak"]);
        else if(kind!=="Plains" && free(u,v-6,7,9) && r()>.42) items.push([u,v,.48,"pine"]);
      }
      layout.features=items.sort((a,b)=>a[1]-b[1]);
      layout.paintSeed=seed;
      layout.kind=kind;
    }
    ctx.scale(image.width/w,image.height/h);
    seed=layout.paintSeed;
    for(const [u,v,z,sprite] of layout.features) painters[sprite](u,v,z);
    // A final clear stroke also protects the road shoulders from stray ink.
    ctx.globalCompositeOperation="destination-out";
    ctx.lineWidth=width+6;
    ctx.strokeStyle="#000";
    ctx.stroke(paths);
    landscapePixels+=tile.pixels;
    landscapes.set(key,tile);
    while (landscapePixels>10000000) {
      const oldest=landscapes.keys().next().value;
      landscapePixels-=landscapes.get(oldest).pixels;
      landscapes.delete(oldest);
    }
    return tile;
  }

  function drawShallows() {
    if (!sound || !["political","terrain"].includes(state.mode)) return;
    ctx.save();
    const zoom=computeImageRect().width*state.view.scale;
    const scale=clamp(zoom/7700,.18,1.2);
    ctx.lineJoin="round";
    const shore=new Path2D();
    for(const edge of state.edges.values()) if(edge.shore) {
      const vertices = edge.drawPoints ||= edge.vertexIds.map(id => state.vertices.get(id)).filter(Boolean);
      if (!visible(edge.drawBounds ||= polygonScreenBounds(vertices), 24)) continue;
      vertices.forEach((vertex,i)=>{
        const p=worldToScreen(vertex);
        if (i) shore.lineTo(p.x,p.y); else shore.moveTo(p.x,p.y);
      });
    }
    for(const [w,c] of [[36,'#80e5dc21'],[22,'#92e4dd42'],[9,'#e5f1ce70']]){
      ctx.strokeStyle=c;ctx.lineWidth=w*scale;ctx.stroke(shore);
    }
    if (zoom>2400) {
      ctx.strokeStyle='#d6fcff50';ctx.lineWidth=1.1;
      const origin=worldToScreen({x:0,y:0});
      const gap=zoom/148;
      ctx.beginPath();
      for(let i=Math.floor(-origin.x/gap);i*gap+origin.x<canvas.width;i++){
        for(let j=Math.floor(-origin.y/gap);j*gap+origin.y<canvas.height;j++){
          const hash=Math.abs(Math.sin(i*47+j*151)*53167);
          if(hash%1<.42) continue;
          const x=origin.x+(i+hash%1)*gap,y=origin.y+(j+(hash*31)%1)*gap;
          ctx.moveTo(x,y);ctx.quadraticCurveTo(x+3,y-3,x+6,y);ctx.quadraticCurveTo(x+9,y+3,x+12,y);
        }
      }
      ctx.stroke();
    }
    ctx.restore();
  }


  // Index each shared border once. Both halves use the same crossing and tangent.
  function indexRoads() {
    const owners = new Map();
    for (const p of state.provinces.values()) {
      p.roads = new Map();
      for (const id of p.edgeIds) {
        const other = owners.get(id);
        if (other) state.edges.get(id).between = [other.id,p.id];
        if (!other) { owners.set(id,p); continue; }
        if (state.edges.get(id).blocked) continue;
        let link = p.roads.get(other.id);
        if (!link) {
          link = {a:other,b:p,edges:[]};
          p.roads.set(other.id,link);
          other.roads.set(p.id,link);
        }
        link.edges.push(state.edges.get(id));
      }
    }
  }

  function crossing(link) {
    if (link.point) return link.point;
    const centers = [link.a,link.b].map(p=>{
      p.loop ||= buildProvinceLoop(p.edgeIds);
      return p.labelPoint ||= polygonLabelPoint(p.loop.points);
    });
    const [a,b] = centers;
    const dx=b.x-a.x, dy=b.y-a.y, d=Math.hypot(dx,dy)||1;
    let best=Infinity;
    for (const edge of link.edges) {
      const vertices=edge.vertexIds.map(id=>state.vertices.get(id));
      for (let i=1;i<vertices.length;i++) {
        const u=vertices[i-1],v=vertices[i];
        const ux=v.x-u.x,uy=v.y-u.y;
        const cross = dx*uy-dy*ux;
        const t=cross ? clamp(((u.x-a.x)*dy-(u.y-a.y)*dx)/cross,.18,.82) : .5;
        const x=u.x+t*ux,y=u.y+t*uy;
        const score=Math.abs((x-a.x)*dy-(y-a.y)*dx)/d+
          .08*Math.hypot(x-(a.x+b.x)/2,y-(a.y+b.y)/2);
        if (score<best) {
          best=score;
          link.point={x,y,dx:dx/d,dy:dy/d};
        }
      }
    }
    return link.point;
  }

  // Use a fixed coordinate system relative to the province center. Roads and
  // artwork share the same transform, including at fractional zoom levels.
  function provinceLayout(province,data,rect) {
    const size=sound ? 10400 : 3200;
    const height=size*rect.height/rect.width;
    if (province.layout && Math.abs(province.layout.height-height)<.001) return province.layout;
    const center=province.labelPoint;
    const project=p=>({x:(p.x-center.x)*size,y:(p.y-center.y)*height});
    const pts=province.loop.points.map(project);
    const radius=pointToPolygonDist({x:0,y:0},pts);
    const x=Math.min(13,radius*.15), y=-Math.min(26,radius*.28);
    const width=Math.min(7,size/(sound ? 1280 : 650));
    // Reserve every possible connection even before either settlement builds.
    const roads=new Path2D();
    for (const [id,link] of province.roads) {
      if (state.details.get(id)?.is_sea) continue;
      const gate=crossing(link);
      if (!gate) continue;
      const end=project(gate);
      const dx=end.x-x,dy=end.y-y,dist=Math.hypot(dx,dy);
      const side=link.a===province ? 1 : -1;
      const bend=side*Math.min(16,dist*.15)/Math.max(1,dist);
      roads.moveTo(x,y);
      roads.bezierCurveTo(x+dx*.34-dy*bend,y+dy*.34+dx*bend,
        end.x-side*gate.dx*dist*.24,end.y-side*gate.dy*dist*.24,end.x,end.y);
    }
    province.layout={size,height,pts,x,y,width,roads,vegetation:data.vegetation ?? 50,
                     rockiness:data.rockiness ?? 50};
    return province.layout;
  }

  function drawLandscape(province, data, pts, townX, townY, inset) {
    if (inset < 21 || state.mode==="logistics") return;
    const rect=computeImageRect(), zoom=rect.width*state.view.scale;
    const layout=provinceLayout(province,data,rect);
    const {x,y,roads}=layout;
    const scale=zoom/layout.size, origin=worldToScreen(province.labelPoint);
    ctx.save();
    ctx.beginPath();
    pts.forEach(p=>ctx.lineTo(p.x,p.y));
    ctx.closePath(); ctx.clip();
    ctx.translate(origin.x,origin.y);
    ctx.scale(scale,scale);
    ctx.lineCap="round";
    ctx.globalAlpha=sound ? clamp((zoom-2000)/1350,0,1) : clamp((zoom-400)/750,0,1);
    const width=clamp(layout.width*scale,2.2,7)/scale;
    const kind=data.terrain || province.biome;
    if ((state.mode==="terrain" || state.mode==="political") && Object.hasOwn(terrainPalette,kind) && kind!=="Sea") {
      const tile=terrainArt(province,kind,layout,scale);
      if(tile) {
        ctx.save();
        if (state.mode==="political") ctx.globalAlpha*=.56;
        ctx.drawImage(tile.image,x+tile.dx,y+tile.dy,tile.w,tile.h);
        ctx.restore();
      }
    }
    if (!data.dirt_road) { ctx.restore(); return; }
    // The town icon stays legible at different zooms. Bridge the last few
    // pixels inside its clearing without moving any of the road branches.
    const approach=new Path2D(roads);
    approach.moveTo(x,y);
    approach.lineTo((townX-origin.x)/scale,(townY-origin.y)/scale);
    for(const [size,color] of [[1,"#71452d"],[.75,"#e4b775"],[.41,"#b47a47"],[.18,"#f0cc8e"]]){
      ctx.strokeStyle=color;ctx.lineWidth=width*size;ctx.stroke(approach);
    }
    ctx.restore();
  }

  // Geography is immutable. Reject whole shapes in map coordinates before projecting vertices.
  function visible(box, pad = 0) {
    const r = computeImageRect(), v = state.view;
    const x = r.offsetX + v.offset.x, y = r.offsetY + v.offset.y;
    const w = r.width * v.scale, h = r.height * v.scale;
    return x + box.maxX*w >= -pad && y + box.maxY*h >= -pad &&
           x + box.minX*w <= canvas.width+pad && y + box.minY*h <= canvas.height+pad;
  }
  // Reuse one outlined glyph strip per town while scrolling. At rest the
  // normal vector lettering uses its exact final font size and stroke.
  let zoomTimer = 0;
  function zoomLabel(province, label) {
    if (province.lettering?.label === label) return province.lettering;
    ctx.font = "bold 21px Georgia";
    const width = ctx.measureText(label).width || 1;
    const image = document.createElement("canvas");
    image.width = Math.ceil(width)+12;
    image.height = 36;
    const ink = image.getContext("2d");
    ink.font = ctx.font;
    ink.textAlign = "center";
    ink.textBaseline = "middle";
    ink.lineJoin = "round";
    ink.lineWidth = 4;
    ink.strokeStyle = sound ? "#fff4da" : "#fff2ceaa";
    ink.strokeText(label,image.width/2,18);
    ink.fillStyle = "#292321";
    ink.fillText(label,image.width/2,18);
    return province.lettering = {label,width,image};
  }

  function drawProvinces(seats) {
    metricBoxes.clear();
    const maxProsperity = Math.max(1, ...Array.from(state.details.values(), p => p.prosperity || 0));
    for (const province of state.provinces.values()) {
      const loop = province.loop ||= buildProvinceLoop(province.edgeIds);
      if (!loop.closed || !loop.points.length) continue;
      const bounds = loop.bounds ||= polygonScreenBounds(loop.points);
      if (!visible(bounds)) continue;
      const pts = loop.points.map(worldToScreen);
      ctx.beginPath();
      pts.forEach((p, idx) => {
        if (idx === 0) ctx.moveTo(p.x, p.y);
        else ctx.lineTo(p.x, p.y);
      });
      ctx.closePath();
      const data = state.details.get(province.id) || {};
      const chosen = isHouseView() ? !!perspective && data.house === perspective : state.selected === province.id;
      let color = state.colors.get(province.id) || "rgba(220,220,220,0.25)";
      if (state.mode === "terrain") {
        color = data.is_sea ? terrainPalette.Sea : terrainPalette[data.terrain || province.biome] || terrainPalette.Plains;
      }
      if (state.mode === "relations" && !data.is_sea) color = relationColor(data);
      if (state.mode === "logistics") color = toRgba(data.prosperity<0?"#a04736":"#438754", .09 + .72*Math.min(1,Math.abs(data.prosperity || 0)/maxProsperity));
      if (state.mode === "military" && !data.is_sea) color = militaryColors[militarySide(data.occupation?.original || data.house)];
      if (ocean.size || state.image.object.src.endsWith("/great_marches.svg")) {
        ctx.fillStyle = "#efe4cc";
        ctx.fill();
      }
      ctx.fillStyle = color;
      ctx.fill();
      if (state.mode === "military" && data.occupation && !data.is_sea) {
        ctx.fillStyle = occupationPattern(data.house_color || militaryColors[militarySide(data.house)]);
        ctx.fill();
      }
      if (chosen || hoverProvinceId === province.id) {
        if (!chosen || state.mode !== "military") {
          ctx.fillStyle = chosen ? "#ffeda644" : "#fffbdf38";
          ctx.fill();
        }
        ctx.strokeStyle = chosen ? "#ffe491" : "#ffefbd";
        ctx.lineWidth = chosen ? 7 : 3;
        ctx.stroke();
      }

      const labelPoint = province.labelPoint ||= polygonLabelPoint(loop.points);
      const c = worldToScreen(labelPoint);
      const label = (province.pass ? "◆ " : "") + (data.port ? "⚓ " : "") + (province.name || province.id);
      const rect = computeImageRect(), ratio = rect.height / rect.width;
      const maxWidth = (bounds.maxX - bounds.minX) * rect.width * state.view.scale;
      const maxHeight = (bounds.maxY - bounds.minY) * rect.height * state.view.scale;
      if (loop.ratio !== ratio) {
        const normalized = p => ({x:p.x, y:p.y*ratio});
        loop.inset = Math.max(0, pointToPolygonDist(normalized(labelPoint), loop.points.map(normalized)));
        loop.ratio = ratio;
      }
      const inset = loop.inset * rect.width * state.view.scale;
      if (province.biome) {
        if (province.pass && state.mode==="political") {
          ctx.save();
          ctx.strokeStyle="#79361f";
          ctx.lineWidth=3.6;
          ctx.stroke();
          ctx.strokeStyle="#ffd88b";
          ctx.lineWidth=1.9;
          ctx.stroke();
          ctx.restore();
        }
        if (inset < 24 || computeImageRect().width*state.view.scale<2110) {
          province.marchOffset = 0;
          const seat = data.royal_seat || data.warden_seat;
          if (seat || (data.capital && inset>10)) {
            ctx.save();
            ctx.beginPath();
            ctx.arc(c.x,c.y,seat?6:2.6,0,Math.PI*2);
            ctx.fillStyle=seat?"#132735":"#ffedbf";
            ctx.fill();
            ctx.strokeStyle=seat?"#ffd383":"#463524";
            ctx.lineWidth=1.2;
            ctx.stroke();
            if (seat) {
              ctx.font="bold 11px Georgia";
              ctx.textAlign="center";
              ctx.fillStyle="#ffe0a1";
              ctx.textBaseline="middle";
              ctx.fillText(data.royal_seat?"♛":"♜",c.x,c.y);
            }
            ctx.restore();
          }
          continue;
        }
      }
      const safeWidth = inset ? Math.min(maxWidth * 0.9, inset * 2 * 0.9) : maxWidth * 0.9;
      const safeHeight = inset ? Math.min(maxHeight * 0.6, inset * 1.6) : maxHeight * 0.6;
      let fontSize = clamp(safeHeight || 0, 8, 21);
      const strip = zoomTimer && state.mode !== "logistics" ? zoomLabel(province,label) : null;
      if (strip) {
        fontSize = clamp(21 * safeWidth / strip.width, 8, fontSize);
      } else {
        ctx.font = "bold " + fontSize + "px Georgia";
        fontSize = clamp(fontSize * safeWidth / (ctx.measureText(label).width || 1), 8, fontSize);
        ctx.font = "bold " + fontSize + "px Georgia";
      }
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.lineJoin = "round";
      ctx.strokeStyle = "#fff2ceaa";
      ctx.lineWidth = 3;
      const metrics = state.mode === "logistics" && !data.is_sea;
      if (metrics && safeWidth < 154) {
        province.marchOffset = Math.min(32,inset*.8);
        ctx.font = "bold 12px Georgia";
        ctx.fillStyle = "#122331";
        ctx.fillText(label,c.x,c.y-14,Math.max(24,safeWidth));
        drawMetrics(data,{x:c.x,y:c.y-5},maxWidth,true);
        continue;
      }
      const banner = !data.is_sea && data.house && data.house !== "Unassigned";
      if (banner) c.y += Math.min(6, inset * .2);
      const townScale = Math.min(1.55, safeWidth/65, (inset-fontSize/2-3)/38);
      const showTown = !data.is_sea && townScale > .24;
      const bannerScale = clamp(safeWidth / 62, .72, 1.35);
      const townX = c.x + (banner && showTown ? 10 * bannerScale : 0);
      if (!data.is_sea && (data.dirt_road || state.mode==="terrain" || state.mode==="political")) {
        drawLandscape(province,data,pts,townX,c.y-fontSize/2-3-12*townScale,inset);
        if (sound && (state.mode==="terrain" || state.mode==="political")) {
          const w=Math.min(safeWidth,strip ? strip.width*fontSize/21 : ctx.measureText(label).width)+14;
          ctx.save();
          ctx.fillStyle=state.mode==="terrain"?"#ffefcaed":"#ffefd4dc";
          ctx.beginPath();
          ctx.roundRect(c.x-w/2,c.y-fontSize*.61,w,fontSize*1.22,5);
          ctx.fill();
          ctx.restore();
        }
      }
      const limit = sound ? Math.max(36,safeWidth) : 10000;
      if (strip) {
        const w = strip.image.width * Math.min(fontSize/21,limit/strip.width);
        const h = strip.image.height * fontSize/21;
        ctx.drawImage(strip.image,c.x-w/2,c.y-h/2,w,h);
      } else {
        if (sound) ctx.strokeStyle="#fff4da";
        ctx.strokeText(label, c.x, c.y, limit);
        ctx.fillStyle = "#292321";
        ctx.fillText(label, c.x, c.y, limit);
      }
      province.marchOffset = Math.min(inset * .68, 17 + Math.max(0,townScale)*27);
      if (showTown) {
        drawTown(townX, c.y-fontSize/2-3-12*townScale, data.housing_tier, townScale, data.royal_seat, data.walls);
      }
      if (banner) {
        const spacing = (data.walls || data.housing_tier > 1 ? 29 : 18) * townScale;
        const x = showTown ? c.x - spacing : c.x;
        drawStandard(data, x, c.y-fontSize/2-3-Math.max(11*bannerScale,12*townScale), bannerScale);
      }
      if (data.royal_seat || data.warden_seat) {
        seats.push({data,c:{x:townX,y:c.y},fontSize,townScale,bannerScale});
      }
      if (safeHeight < 37 || safeWidth < 58) continue;
      let badge = "";
      if (metrics) drawMetrics(data,{x:c.x,y:c.y+fontSize/2+4},safeWidth,false);
      if (state.mode === "military" && !data.is_sea && !data.fogged) badge = (data.present || 0) + (data.present === 1 ? " unit" : " units");
      if (state.mode === "political" && data.capital && data.house) badge = (data.warden_seat ? "Warden · " : data.royal_seat ? "King · " : "") + data.house;
      if (data.rebellion && state.mode === "political") badge = data.rebellion.mobilizing ? "Rebellion" : "Plot";
      if (state.mode === "political" || state.mode === "military") {
        if (data.occupation) badge = "Occupied";
        if (data.siege) badge = "Siege";
      }
      if (badge) {
        ctx.font = "600 12px Segoe UI";
        const w = ctx.measureText(badge).width + 18;
        const y = c.y + fontSize / 2 + 13;
        if (w > safeWidth) continue;
        ctx.fillStyle=data.siege || (data.rebellion && state.mode === "political") ? "#852d25" : "#14232de8"; ctx.beginPath();ctx.roundRect(c.x-w/2,y-9,w,19,4);ctx.fill();
        ctx.fillStyle="#ffe5ac";ctx.fillText(badge,c.x,y);
      }
    }
  }

  // Paint after all borders so seats remain visible at overview zoom.
  function drawSeat({data,c,fontSize,townScale,bannerScale}) {
    ctx.save();
    const scale = clamp(townScale, .88, 1.2);
    ctx.translate(c.x, c.y - fontSize/2 - (townScale > .24 ? Math.max(27*townScale, 18*bannerScale) + 11 : 21*bannerScale + 12));
    ctx.scale(scale, scale);
    ctx.fillStyle = "#14232d";
    ctx.strokeStyle = data.royal_seat ? "#ffda5c" : "#ecf8ff";
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.arc(0,0,11,0,Math.PI*2);
    ctx.fill();
    ctx.stroke();
    ctx.beginPath();
    if (data.royal_seat) {
      ctx.moveTo(-8,-4); ctx.lineTo(-4,0); ctx.lineTo(0,-7);
      ctx.lineTo(4,0); ctx.lineTo(8,-4); ctx.lineTo(6,5); ctx.lineTo(-6,5);
    } else {
      ctx.moveTo(-7,-6);
      for (const [x,y] of [[-4,-6],[-4,-3],[-2,-3],[-2,-6],[2,-6],[2,-3],[4,-3],[4,-6],[7,-6],[7,0],[5,1],[6,6],[-6,6],[-5,1],[-7,0]]) ctx.lineTo(x,y);
    }
    ctx.closePath();
    ctx.fillStyle = ctx.strokeStyle;
    ctx.fill();
    if (data.warden_seat) {
      ctx.fillStyle = "#14232d";
      ctx.fillRect(-1.6,1,3.2,6);
    }
    ctx.restore();
  }

  function drawEdges() {
    const detail = state.aspect ? clamp(computeImageRect().width*state.view.scale/3100,.38,1) : 1;
    ctx.strokeStyle = "#473428";
    ctx.lineWidth = 1.25;
    for (const edge of state.edges.values()) {
      const verts = edge.drawPoints ||= edge.vertexIds.map(id => state.vertices.get(id)).filter(Boolean);
      if (verts.length < 2 || !visible(edge.drawBounds ||= polygonScreenBounds(verts), 16)) continue;
      if (sound) {
        ctx.lineWidth = edge.shore ? 1.3 : .65;
        ctx.strokeStyle = edge.shore ? "#31362a" : "#392c2599";
      }
      ctx.beginPath();
      verts.forEach((v, idx) => {
        const s = worldToScreen(v);
        if (idx === 0) ctx.moveTo(s.x, s.y);
        else ctx.lineTo(s.x, s.y);
      });
      if (state.mode==="political" && edge.between &&
          state.details.get(edge.between[0])?.house !== state.details.get(edge.between[1])?.house) {
        ctx.strokeStyle="#34232d";
        ctx.lineWidth=2.25;
      }
      if (edge.shore) {
        ctx.save();
        ctx.strokeStyle="#d3ffef33";
        ctx.lineWidth=5;
        ctx.stroke();
        ctx.restore();
      }
      ctx.stroke();
      if (edge.feature) {
        ctx.save();
        const river=edge.feature==="river";
        ctx.lineJoin=ctx.lineCap="round";
        ctx.lineWidth=(river?5:6)*detail;
        ctx.strokeStyle=river?"#183c52":"#403831";
        ctx.stroke();
        ctx.lineWidth=(river?3:4)*detail;
        ctx.strokeStyle=river?"#72c3df":"#a49a88";
        ctx.stroke();
        if (!river) {
          let last=worldToScreen(verts[0]);
          for (const v of verts) {
            const s=worldToScreen(v);
            if (Math.hypot(s.x-last.x,s.y-last.y)<12) continue;
            last=s;
            ctx.beginPath();
            ctx.moveTo(s.x-6*detail,s.y+3*detail);
            ctx.lineTo(s.x,s.y-6*detail);
            ctx.lineTo(s.x+6*detail,s.y+3*detail);
            ctx.closePath();
            ctx.fillStyle="#dfd7c5";
            ctx.fill();
            ctx.strokeStyle="#4a423b";
            ctx.lineWidth=1.5;
            ctx.stroke();
          }
        }
        if (!edge.blocked && edge.between) {
          const [a,b]=edge.between, link=state.provinces.get(a).roads.get(b);
          const point=crossing(link), s=worldToScreen(point);
          ctx.translate(s.x,s.y);
          ctx.scale(detail,detail);
          ctx.rotate(Math.atan2(point.dy,point.dx));
          ctx.fillStyle="#442e20";
          ctx.fillRect(-9,-5,18,10);
          ctx.fillStyle="#ffdb88";
          ctx.fillRect(-8,-3,16,6);
          if (river) for (let x=-5;x<=5;x+=5) {
            ctx.fillStyle="#986031";
            ctx.fillRect(x,-3,1,6);
          }
        }
        ctx.restore();
      }
      if (state.mode==="relations" && regionEdges.has(edge.id)) {
        ctx.save();
        ctx.lineCap="round";
        ctx.strokeStyle="#fff5ec";
        ctx.lineWidth=6;
        ctx.stroke();
        ctx.strokeStyle="#6837ad";
        ctx.lineWidth=3.5;
        ctx.stroke();
        ctx.restore();
      }
    }
  }

  const bannerLayer = document.getElementById("army-banners");
  let flags = [], marchPreview = null;
  document.addEventListener("low:march-preview",event=>{
    marchPreview = event.detail && {...event.detail,preview:true};
    draw();
  });
  let perspective, home, overlord, region;
  const isHouseView = () => state.mode === "relations" || state.mode === "military";
  const militarySides = new Map();
  function militarySide(house) {
    return militarySides.get(house) || "neutral";
  }
  const regionEdges = new Set();
  const mapKey = document.getElementById("map-key");
  function updateKey() {
    const relations = state.mode === "relations";
    const selected = [...state.details.values()].find(p => p.house === perspective)?.politics;
    if (state.mode === "military") {
      militarySides.clear();
      for (const name of selected?.military_allies || []) militarySides.set(name, "ally");
      for (const name of selected?.military_enemies || []) militarySides.set(name, "enemy");
      if (perspective) militarySides.set(perspective, "selected");
      legend.querySelector("[data-side=selected]").textContent = perspective ? "House " + perspective : "Select a house";
      legend.querySelector("button").hidden = !home || perspective === home;
    }
    overlord = selected?.liege;
    region = selected?.region;
    regionEdges.clear();
    if (relations && region) {
      // Each internal border belongs to two settlements in the region.
      for (const p of state.provinces.values()) {
        if (state.details.get(p.id)?.politics?.region !== region) continue;
        for (const id of p.edgeIds) {
          if (regionEdges.has(id)) regionEdges.delete(id);
          else regionEdges.add(id);
        }
      }
    }
    mapKey.classList.toggle("metrics", state.mode === "logistics");
    mapKey.hidden = !relations && state.mode !== "logistics" && state.mode !== "terrain";
    mapKey.querySelector("button").hidden = !relations || perspective === home;
    mapKey.querySelector("span").textContent = relations
      ? "Opinions of House " + (perspective || "—") + " · Yellow: selected"

        + (region ? " · Violet outline: " + region : "")
      : "";
    if (state.mode === "terrain") {
      for (const [name, color] of Object.entries(terrainPalette)) {
        const tag = document.createElement("b");
        tag.textContent = name;
        tag.style.setProperty("--swatch", color);
        tag.className = "terrain-label";
        mapKey.querySelector("span").append(tag);
      }
    }
    if (state.mode === "logistics") {
      for (const name of ["Population","Prosperity","Stability","Fishing richness"]) {
        const tag = document.createElement("b");
        tag.textContent = name;
        mapKey.querySelector("span").append(tag);
      }
    }
  }
  mapKey.querySelector("button").onclick = legend.querySelector("button").onclick = () => {
    perspective = home;
    updateKey();
    draw();
    if (!tooltip.hidden) renderHover();
  };

  function relationColor(data) {
    if (perspective && data.house===perspective) return "#ffdc66";

    const score = data.politics?.views?.[perspective]?.score || 0;
    const tint = score > 0 ? [25,142,81] : [193,37,44];
    const weight = Math.sqrt(Math.abs(score)/100);
    return "rgb(" + tint.map(x => Math.round(255+(x-255)*weight)).join(",") + ")";
  }

  function routePoint(pid) {
    const province = state.provinces.get(pid);
    if (!province?.labelPoint) return null;
    const p = worldToScreen(province.labelPoint);
    return {x:p.x + (province.marchOffset || 0), y:p.y - 24};
  }

  function raidBorder(from, to) {
    const origin = state.provinces.get(from), target = state.provinces.get(to);
    if (!origin || !target) return;
    const shared = origin.edgeIds.filter(id => target.edgeIds.includes(id));
    const edge = state.edges.get(shared[Math.floor(shared.length/2)]);
    if (!edge) return;
    const ids = edge.vertexIds, mid = (ids.length-1)/2;
    const a = worldToScreen(state.vertices.get(ids[Math.floor(mid)]));
    const b = worldToScreen(state.vertices.get(ids[Math.ceil(mid)]));
    return {x:(a.x+b.x)/2, y:(a.y+b.y)/2};
  }

  function placeFlags() {
    const placed = [];
    for (const {button, path, progress} of flags) {
      const p = routePoint(path[0]);
      button.hidden = !p;
      if (!p) continue;
      const border = button.dataset.raid && raidBorder(path[0],button.dataset.raid);
      if (border) Object.assign(p,border);
      const next = !border && progress && routePoint(path[1]);
      if (next) {
        p.x += (next.x-p.x) * progress;
        p.y += (next.y-p.y) * progress;
      }
      // Fan out co-located banners while keeping the town below them visible.
      const origin = p.x;
      let slot = 0;
      while (placed.some(q => Math.abs(q.x-p.x)<32 && Math.abs(q.y-p.y)<36)) {
        slot++;
        p.x = origin + (slot%2 ? -1 : 1)*Math.ceil(slot/2)*33;
      }
      placed.push(p);
      button.style.transform = "translate(" + Math.round(p.x-14) + "px," + Math.round(p.y-22) + "px)";
    }
  }

  let wagons = [], animationFrame = 0, started = 0;
  function updateWagons() {
    const incoming = JSON.parse(document.getElementById("wagon-data").textContent);
    const previous = new Map(wagons.filter(w => !w.arriving).map(w => [w.id, w]));
    const next = incoming.map(w => {
      const old = previous.get(w.id);
      previous.delete(w.id);
      if (old && (old.path[0] !== w.path[0] || old.progress !== w.progress)) {
        w.start = old.path;
        w.from = old.progress;
      }
      return w;
    });
    for (const w of previous.values()) if (w.own) next.push({...w, arriving:true, start:w.path});
    wagons = next;
    cancelAnimationFrame(animationFrame);
    started = performance.now();
    if (next.some(w => w.start)) animationFrame = requestAnimationFrame(animateTraffic);
  }

  function drawDraftHorse(stride) {
    ctx.save();
    ctx.translate(16, 0);
    ctx.lineJoin = ctx.lineCap = "round";
    ctx.strokeStyle = "#312019";
    ctx.lineWidth = 1.4;
    // Far and near pairs move in opposite phases while crossing a border.
    for (const side of [-1, 1]) {
      for (const end of [-1, 1]) {
        const x = end * 3, step = side * end * stride;
        ctx.beginPath();
        ctx.moveTo(x, 0);
        ctx.lineTo(x + end * .6 + step, 2.4);
        ctx.lineTo(x + side + step * 1.8, 5 - Math.max(0, step));
        ctx.stroke();
      }
    }
    ctx.beginPath();
    ctx.moveTo(-4,-3);
    ctx.quadraticCurveTo(-7,-4,-7,1);
    ctx.lineTo(-8,2);
    ctx.lineWidth = 2;
    ctx.stroke();
    // Back, arched neck, ear, muzzle and chest.
    ctx.beginPath();
    ctx.moveTo(-5,-1);
    ctx.quadraticCurveTo(-5,-5,-1,-3.6);
    ctx.lineTo(2,-3.6);
    ctx.quadraticCurveTo(3,-7.5,5,-8);
    ctx.lineTo(5,-9.5);
    ctx.lineTo(6.5,-7.5);
    ctx.lineTo(9,-5);
    ctx.lineTo(8,-3.6);
    ctx.lineTo(5.7,-4.5);
    ctx.quadraticCurveTo(5,1,2,1);
    ctx.lineTo(-3,1);
    ctx.closePath();
    ctx.fillStyle = "#ad5b30";
    ctx.fill();
    ctx.lineWidth = 1.1;
    ctx.stroke();
    ctx.fillStyle = "#251816";
    ctx.fillRect(5.8,-6.9,1,1);
    ctx.strokeStyle = "#ffda8b";
    ctx.beginPath();
    ctx.moveTo(2,-3.8);ctx.lineTo(3,.4);
    ctx.stroke();
    ctx.restore();
  }

  function drawWagons() {
    const progress = Math.min(1, (performance.now()-started)/480);
    const drawn = new Set();
    for (const wagon of wagons) {
      if (wagon.arriving && progress >= 1) continue;
      const key = wagon.path.join("/") + (wagon.arriving ? "/arrival" : "");
      if (drawn.has(key)) continue;
      drawn.add(key);
      const points = wagon.path.map(pid => ocean.get(pid)?.point || state.provinces.get(pid)?.labelPoint);
      if (!points[0] || !points[1]) continue;
      const [a,b] = points.map(worldToScreen);
      const fraction = wagon.progress ?? .5;
      let x = a.x+(b.x-a.x)*fraction, y = a.y+(b.y-a.y)*fraction;
      if (wagon.start && progress < 1) {
        const prior = wagon.start.map(pid => ocean.get(pid)?.point || state.provinces.get(pid)?.labelPoint);
        if (prior.every(Boolean)) {
          const [u,v] = prior.map(worldToScreen);
          const from = wagon.from ?? fraction;
          const px = u.x+(v.x-u.x)*from, py = u.y+(v.y-u.y)*from;
          const target = wagon.arriving ? b : {x,y};
          x = px+(target.x-px)*progress;
          y = py+(target.y-py)*progress;
        }
      }
      if (x < -48 || y < -48 || x > canvas.width+48 || y > canvas.height+48) continue;
      const angle = Math.atan2(b.y-a.y,b.x-a.x);
      ctx.save();
      if (wagon.ship) ctx.translate(x,y);
      else ctx.translate(x-7*Math.sin(angle),y+7*Math.cos(angle));
      const scale = clamp(.84 * Math.sqrt(state.view.scale), .8, 1.35);
      if (wagon.danger && wagon.own && !wagon.arriving) {
        ctx.fillStyle = "#8b2e21";
        ctx.beginPath(); ctx.arc(0,-13,6,0,Math.PI*2); ctx.fill();
        ctx.fillStyle = "#fff0bd"; ctx.font = "bold 11px Georgia";
        ctx.textAlign = "center"; ctx.textBaseline = "middle"; ctx.fillText("!",0,-13);
      }
      ctx.scale(b.x < a.x ? -scale : scale, scale);
      if (wagon.ship) {
        ctx.strokeStyle = "#162d36";
        ctx.lineWidth = 1.5;
        ctx.fillStyle = "#b66f40";
        ctx.beginPath();
        ctx.moveTo(-12,0); ctx.lineTo(13,0); ctx.lineTo(7,6); ctx.lineTo(-8,6);
        ctx.closePath(); ctx.fill(); ctx.stroke();
        ctx.fillStyle = "#ffedbd";
        ctx.beginPath();
        ctx.moveTo(-2,-1); ctx.lineTo(-2,-17); ctx.lineTo(9,-2);
        ctx.closePath(); ctx.fill(); ctx.stroke();
        ctx.fillStyle = "#b8ebf0";
        ctx.fillRect(-11,7,19,1);
        ctx.restore();
        continue;
      }
      ctx.translate(-8, 0);
      if (wagon.military) {
        ctx.fillStyle="#283446";
        ctx.fillRect(-9,-24,16,15);
        ctx.fillStyle="#ffe9ab";
        ctx.font="13px Georgia";
        ctx.fillText("⚔",-8,-12);
      }
      ctx.globalAlpha = wagon.own ? 1 : .75;
      ctx.lineWidth = 1.4;
      ctx.strokeStyle = "#362618";
      ctx.beginPath();
      ctx.roundRect(-7,-6,12,8,[4,4,1,1]);
      ctx.fillStyle = wagon.own ? "#ffe1a0" : "#d6c4a9";
      ctx.fill(); ctx.stroke();
      ctx.fillStyle = "#8a522d";
      ctx.fillRect(-8,0,15,3);
      ctx.strokeRect(-8,0,15,3);
      ctx.beginPath();ctx.moveTo(6,2);ctx.lineTo(18,-1);ctx.stroke();
      drawDraftHorse(wagon.start && progress < 1 ? Math.sin(progress * Math.PI * 6) : 0);
      for (const axle of [-5,4]) {
        ctx.beginPath();ctx.arc(axle,3,2.3,0,2*Math.PI);
        ctx.fillStyle = "#e2ad61";ctx.fill();ctx.stroke();
      }
      ctx.restore();
    }
    if (progress < 1 && wagons.some(w => w.start)) {
      cancelAnimationFrame(animationFrame);
      animationFrame = requestAnimationFrame(animateTraffic);
    }
  }

  function drawSupplyLines() {
    const seen = new Set();
    ctx.save();
    for (const {button} of flags) {
      const selected = button.getAttribute("aria-pressed") === "true";
      if (!button.dataset.line || (!selected && state.mode !== "military")) continue;
      const line = JSON.parse(button.dataset.line);
      if (line.length < 2) continue;
      const points = line.map(pid => state.provinces.get(pid)?.labelPoint);
      if (points.some(p => !p) || seen.has(line.join("/"))) continue;
      seen.add(line.join("/"));
      const road = points.map(worldToScreen);
      ctx.beginPath();
      for (const p of road) ctx.lineTo(p.x, p.y + 9);
      ctx.strokeStyle = "#0b302ed9";
      ctx.lineWidth = selected ? 5 : 3;
      ctx.setLineDash([]);
      ctx.stroke();
      ctx.strokeStyle = button.dataset.status === "hungry" ? "#ff996d" : "#98ffda";
      ctx.setLineDash([5,4]);
      ctx.lineWidth = selected ? 2.8 : 1.6;
      ctx.stroke();
      const depot = road.at(-1);
      ctx.setLineDash([]);
      ctx.fillStyle = "#123936";
      ctx.fillRect(depot.x-5,depot.y+4,10,10);
      ctx.strokeRect(depot.x-5,depot.y+4,10,10);
    }
    ctx.restore();
  }

  // Only traffic moves between simulation frames. Save the painted map
  // once per animation and invalidate it on every ordinary map redraw.
  const scenery = document.createElement("canvas");
  let sceneryReady = false, mapFrame = 0;
  function animateTraffic() {
    animationFrame = 0;
    if (mapFrame) return; // The scheduled redraw will paint and reschedule traffic.
    if (!sceneryReady || canvas.width !== scenery.width || canvas.height !== scenery.height) {
      draw();
      return;
    }
    ctx.clearRect(0,0,canvas.width,canvas.height);
    ctx.drawImage(scenery,0,0);
    drawTraffic();
  }
  function scheduleMap() {
    if (!mapFrame) mapFrame = requestAnimationFrame(draw);
  }
  function draw() {
    if (mapFrame) cancelAnimationFrame(mapFrame);
    mapFrame = 0;
    sceneryReady = false;
    resizeCanvasIfNeeded();
    frameRect = computeImageRect();
    try { paintMap(); } finally { frameRect = null; }
  }

  function paintMap() {
    ctx.clearRect(0,0,canvas.width,canvas.height);
    if (ocean.size) drawOcean(); else drawBackground();
    const seats = [];
    drawShallows();
    drawProvinces(seats);
    drawEdges();
    seats.forEach(drawSeat);
    if (sound && state.mode==="political" && computeImageRect().width*state.view.scale<2110) {
      ctx.save();
      ctx.font="bold 14px Georgia";
      ctx.textAlign="center";
      ctx.lineJoin="round";
      ctx.lineWidth=3;
      ctx.strokeStyle="#172d35";
      ctx.fillStyle="#fff2cd";
      for (const p of state.provinces.values()) {
        const d=state.details.get(p.id);
        if (!p.labelPoint || !(d?.royal_seat || d?.warden_seat)) continue;
        const c=worldToScreen(p.labelPoint);
        const name=d.royal_seat ? "Royal lands" : d.politics?.region || d.house;
        ctx.strokeText(name,c.x,c.y+21);
        ctx.fillText(name,c.x,c.y+21);
      }
      ctx.restore();
    }
    drawSupplyLines();
    for (const p of state.details.values()) {
      for (const march of p.marches || []) drawMarch(march);
    }
    if (canvas.width && canvas.height && performance.now()-started < 480 && wagons.some(w => w.start)) {
      if (scenery.width !== canvas.width) scenery.width = canvas.width;
      if (scenery.height !== canvas.height) scenery.height = canvas.height;
      const background = scenery.getContext("2d");
      background.clearRect(0,0,canvas.width,canvas.height);
      background.drawImage(canvas,0,0);
      sceneryReady = true;
    }
    drawTraffic();
    placeFlags();
  }

  function drawTraffic() {
    drawWagons();
    drawFleet();
    if (marchPreview) drawMarch(marchPreview);
  }

  function drawMarch(march) {
    const line = march.path.map(routePoint);
    if (line.length < 2 || line.some(p => !p)) return;
    const [start,next] = line;
    if (march.progress) {
      start.x += (next.x-start.x) * march.progress;
      start.y += (next.y-start.y) * march.progress;
    }
    const color = march.hostile ? "#ff795f" : march.attack ? "#ffd276" : "#fff0a1";
    ctx.save();
    ctx.globalAlpha = march.preview ? .72 : 1;
    ctx.beginPath();
    line.forEach(p => ctx.lineTo(p.x,p.y));
    ctx.lineWidth = 5;
    ctx.strokeStyle = "#172731";
    ctx.stroke();
    ctx.lineWidth = 2;
    ctx.strokeStyle = color;
    if (march.preview) ctx.setLineDash([6,5]);
    ctx.stroke();
    ctx.setLineDash([]);
    const end = line.at(-1), prev = line.at(-2);
    ctx.translate(end.x,end.y);
    ctx.rotate(Math.atan2(end.y-prev.y,end.x-prev.x));
    ctx.beginPath();
    ctx.moveTo(4,0); ctx.lineTo(-10,-7); ctx.lineTo(-10,7); ctx.closePath();
    ctx.fillStyle = color;
    ctx.strokeStyle = "#14232d";
    ctx.fill(); ctx.stroke(); ctx.restore();
    if (march.weeks) {
      const text = march.weeks + (march.weeks===1 ? " week" : " weeks");
      ctx.save();
      ctx.font="bold 13px Segoe UI";
      const w = ctx.measureText(text).width+22;
      const x = Math.max(4,Math.min(canvas.clientWidth-w-4,end.x-w/2));
      const y = end.y>64 ? end.y-58 : end.y+30;
      ctx.fillStyle="#10222e"; ctx.strokeStyle="#e6bf78";
      ctx.beginPath(); ctx.roundRect(x,y,w,25,5); ctx.fill(); ctx.stroke();
      ctx.fillStyle="#ffdc92"; ctx.textAlign="center"; ctx.textBaseline="middle";
      ctx.fillText(text,x+w/2,y+12);
      ctx.restore();
    }
  }

  function zoomAt(focusPx, factor) {
    const rect = computeImageRect();
    const preWorld = screenToWorld(focusPx);
    const newScale = clamp(state.view.scale * factor, sound ? 1 : .4, sound ? 12 : 6);
    state.view.scale = newScale;
    state.view.offset.x = focusPx.x - rect.offsetX - preWorld.x * rect.width * state.view.scale;
    state.view.offset.y = focusPx.y - rect.offsetY - preWorld.y * rect.height * state.view.scale;
    if (sound) {
      state.view.offset.x = clamp(state.view.offset.x,rect.width*(1-newScale),0);
      state.view.offset.y = clamp(state.view.offset.y,rect.height*(1-newScale),0);
    }
  }

  function panBy(dx, dy) {
    state.view.offset.x += dx;
    state.view.offset.y += dy;
    scheduleMap();
  }

  function renderHover() {
    const water=ocean.get(hoverProvinceId), vessel=vessels.find(b=>b.id===hoverProvinceId);
    const d = water || vessel || state.details.get(hoverProvinceId);
    if (!d) { tooltip.hidden = true; return; }
    if (!pointer || state.pan.active) return;
    const politics = d.politics || {};
    const fmt = n => Number(n || 0).toLocaleString();
    const signed = n => (n > 0 ? "+" : "") + fmt(n);
    const add = (tag, text, parent = tooltip) => {
      const node = document.createElement(tag);
      node.textContent = text;
      parent.append(node);
      return node;
    };
    const row = (label, value) => {
      const line = add("div", "");
      add("span", label, line);
      add("b", value, line);
      return line;
    };
    tooltip.replaceChildren();
    if(water||vessel){
      add("strong",water?d.name:d.kind==="war"?"Naval fleet":"Fishing boat");
      for(const [label,value] of (water?waterRows(d):shipRows(d)))row(label,value);
      tooltip.hidden=false;tooltip.style.display="block";positionTooltip(pointer);return;
    }
    add("small", ({political:"Houses", terrain:"Terrain", relations:"Political", military:"Military", logistics:"Logistics"})[state.mode]
      + (d.royal_seat ? " · Royal seat" : d.warden_seat ? " · Warden seat" : d.capital ? " · House seat" : ""));
    add("strong", d.name);
    for (const id of state.provinces.get(hoverProvinceId)?.edgeIds || []) {
      const edge=state.edges.get(id);
      if (!edge?.feature) continue;
      const other=edge.between.find(pid=>pid!==hoverProvinceId);
      const name=state.provinces.get(other)?.name || other;
      row(edge.feature==="river"?"River":"Ridge", (edge.blocked?"Blocked toward ":"Crossing to ")+name);
    }
    if (state.provinces.get(hoverProvinceId)?.pass) row("Trade pass","No alternate land route");
    if (d.house && d.house !== "Unassigned") {
      const side = state.mode === "military" ? militarySide(d.house) : politics.stance;
      row("House " + d.house, sideNames[side]).dataset.side = side;
    }
    if (d.siege && !d.fogged) row("Besieged by", d.siege.attacker);
    if (d.occupation) row("Original house", d.occupation.original);
    if (d.is_sea) {
      row("Terrain", "Sea");
    } else if (state.mode === "terrain") {
      if (politics.region) row("Region", politics.region);
      row("Terrain", d.terrain || state.provinces.get(hoverProvinceId)?.biome || "Unknown");
      if (d.entry_cost) row(d.dirt_road ? "Dirt road · Entry" : "Land entry", d.entry_cost+" weeks at speed 1");
      if (d.vegetation != null) row("Vegetation", d.vegetation + "%");
      if (d.rockiness != null) row("Rockiness", d.rockiness + "%");
      if (d.temperature != null) row("Temperature", Math.round(d.temperature) + "°");
    } else if (state.mode === "relations") {
      if (politics.ruler) row(politics.rank || "Ruler",politics.ruler);
      if (d.house===overlord) row("Overlord of",perspective);
      if (politics.liege) row("Liege",politics.liege);
      if (politics.personality) row(politics.regent ? "Regent" : "Character",politics.personality);
      if (politics.activity) add("small",politics.activity);
      if (d.house === perspective) {
        row("Selected house", perspective);
        add("small", "Hover another house to see its opinion of this house.");
      } else {
        const view = politics.views?.[perspective];
        row(d.house + " toward " + perspective, signed(view?.score || 0));
        for (const [reason,n] of Object.entries(view?.factors || {})) row(reason,signed(n));
        if (view?.memories.length) row("Memories", [...new Set(view.memories)].join(", "));
        if (!view || !Object.keys(view.factors).length) row("Neutral","No active modifiers");
        add("small", "Click to see opinions of House " + d.house);
      }
    } else if (state.mode === "political") {
      if (politics.ruler) row(politics.royal ? "King" : politics.rank === "Warden" ? "Warden" : "House head", politics.ruler);
      if (politics.heir) row("Heir", politics.heir);
      if (politics.rank) row(politics.rank, politics.region);
      if (politics.liege) row("Pays " + politics.dues + "% to", "House " + politics.liege);
      if (politics.seat) row("Seat", politics.seat);
      if (politics.personality) row("Character",politics.personality);
      if (politics.activity) add("small",politics.activity);
      if (politics.style) row("Outlook", politics.style);
      if (politics.warden_allegiance != null) row("Warden allegiance", politics.warden_allegiance + " / 100");
      if (politics.allegiance != null) row("Crown allegiance", politics.allegiance + " / 100");

      if (politics.allies) row("Allies", politics.allies.join(", ") || "None");
      if (politics.wars) row("At war with", politics.wars.join(", ") || "None");
      if (politics.warning) row("Mobilizing against", politics.warning);
      if (politics.revolt) row("Revolt due", politics.revolt);
      if (d.rebellion) row("Succession plot", d.rebellion.due);
      if (d.terrain) row("Terrain", d.terrain);
    } else if (state.mode === "logistics") {
      const all = hoverMetric == null || hoverMetric < 0;
      if (all || hoverMetric === 0) {
        row("Residents", fmt(d.population));
        row("Natural growth / month", signed(d.growth));
        row("Housing capacity", fmt(d.housing));
        if (d.population > d.housing) row("Over capacity", fmt(d.population-d.housing));
        if (d.freezing_weeks) row("Freezing", d.freezing_weeks + " weeks");
        if (d.hunger_weeks) row("Hunger", d.hunger_weeks + " weeks");
        row("Last monthly change", d.population_change == null ? "No report yet" : signed(d.population_change));
        row("Workers / jobs", fmt(d.workers) + " / " + fmt(d.jobs));
      }
      if (all || hoverMetric === 1) {
        row("Prosperity", Number(d.prosperity || 0).toFixed(1));
        row("Projected / month", signed(d.prospect));

        const shortages = Object.entries(d.stockpiles || {}).filter(([,v]) => v < 0).map(([k]) => k);
        row("Deficits", shortages.join(", ") || "None");
        if (!all) row("Stability",fmt(d.stability));
      }
      if (all || hoverMetric === 2) {
        row("Stability", fmt(d.stability));
        row("Tax rate", fmt(d.tax_rate) + "%");
        for (const [reason,n] of Object.entries(d.factors || {})) if (n) row(reason,signed(n));
      }
    } else if (state.mode === "military") {
      if (d.house && d.house !== "Unassigned") {
        if (d.occupation) row("Occupied by", d.house);
        row("Military strength", fmt(politics.military_strength));
        row("House units", fmt(politics.unit_count));
        row("Allies", politics.military_allies?.join(", ") || "None").dataset.side = "ally";
        row("At war with", politics.military_enemies?.join(", ") || "None").dataset.side = "enemy";
      }
      row("Units here", d.fogged ? "Out of sight" : fmt(d.present));
      for (const f of d.forces || []) {
        row(f.kind + " · " + (f.house || "Unassigned"), fmt(f.count) + " × " + f.unit).dataset.side = militarySide(f.house);
      }
      if (!d.fogged) row("In training", fmt((d.units_state || []).reduce((n,u) => n + u.count, 0)));
      row("Fortifications", ["Open town", "Palisade", "Stone walls", "Citadel"][d.walls || 0]);
      row("Garrison defense", signed(d.defense) + "%");
    }
    tooltip.hidden = false;
    tooltip.style.display = "block";
    positionTooltip(pointer);
  }

  function handleProvinceHover(evt, redraw = true) {
    if (state.pan.active) return;
    pointer = evt;
    const rect = canvas.getBoundingClientRect();
    const world=screenToWorld({x:evt.clientX-rect.left,y:evt.clientY-rect.top});
    const province=waterHit(world)||findProvinceAt(world);
    canvas.style.cursor = province ? "pointer" : "default";
    const nextId = province?.id || null;
    const metric = metricBoxes.get(nextId)?.findIndex(box =>
      evt.clientX-rect.left >= box.x && evt.clientX-rect.left <= box.x+box.w &&
      evt.clientY-rect.top >= box.y && evt.clientY-rect.top <= box.y+box.h);
    if (nextId !== hoverProvinceId || metric !== hoverMetric) {
      hoverMetric = metric;
      hoverProvinceId = nextId;
      tooltip.hidden = true;
      clearTimeout(hoverTimer);
      if (redraw) scheduleMap();
      if (nextId) hoverTimer = setTimeout(renderHover, 120);
    }
    if (!tooltip.hidden) positionTooltip(evt);
  }

  function positionTooltip(evt) {
    const left = evt.clientX + tooltip.offsetWidth + 24 > innerWidth
      ? evt.clientX - tooltip.offsetWidth - 16 : evt.clientX + 16;
    tooltip.style.left = Math.max(8, left) + "px";
    tooltip.style.top = Math.max(8, Math.min(innerHeight - tooltip.offsetHeight - 12, evt.clientY + 15)) + "px";
  }

  function handleProvinceClick(evt) {
    if (state.pan.active) return;
    const rect = canvas.getBoundingClientRect();
    const pos = { x: evt.clientX - rect.left, y: evt.clientY - rect.top };
    const world = screenToWorld(pos);
    const hit=waterHit(world);
    if(hit){
      if(hit.kind)document.dispatchEvent(new CustomEvent("low:vessel",{detail:hit}));
      selectedWater=hit.kind?(ocean.has(hit.position)?hit.position:hit.bay):hit.id;
      showWater();draw();return;
    }
    selectedWater=null;showWater();
    const province = findProvinceAt(world);
    if (province) {
      clearTimeout(hoverTimer);
      tooltip.hidden = true;
      const panel = document.getElementById("panel");
      const picking = !panel.inert && (panel.dataset.current === "Trade" ||
        document.querySelector('#pick-target[aria-pressed="true"]'));
      const managingOwnTown = !panel.inert && panel.querySelector("#choose") && state.details.get(province.id)?.owned;
      if (isHouseView() && !picking && (!managingOwnTown || (state.mode === "military" && perspective !== home))) {
        const town = state.details.get(province.id);
        if (town?.house && !town.is_sea) {
          perspective = town.house;
          updateKey();
          draw();
          renderHover();
        }
        return;
      }
      document.dispatchEvent(new CustomEvent("low:province", {detail:province.id}));
    }
  }

  function toRgba(hex, alpha) {
    if (!hex || typeof hex !== "string") return null;
    if (typeof hex !== "string") return null;
    const normalized = hex.replace("#", "");
    if (normalized.length !== 6) return null;
    const r = parseInt(normalized.slice(0, 2), 16);
    const g = parseInt(normalized.slice(2, 4), 16);
    const b = parseInt(normalized.slice(4, 6), 16);
    if ([r, g, b].some(Number.isNaN)) return null;
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  // Related houses share a hue. Keep each banner's original color and
  // adjust the land shade only where adjacent houses would look alike.
  const houseShades = new Map();
  function chooseHouseShades() {
    const borders = new Map(), colors = new Map();
    for (const [id,p] of state.provinces) {
      const town=state.details.get(id), house=town?.house;
      if (!house || !/^#[0-9a-f]{6}$/i.test(town.house_color)) continue;
      colors.set(house,town.house_color);
      if (!borders.has(house)) borders.set(house,new Set());
      for (const neighbor of p.roads.keys()) {
        const other=state.details.get(neighbor)?.house;
        if (other && other!==house) borders.get(house).add(other);
      }
    }
    const rgb = hex => hex.slice(1).match(/../g).map(c=>parseInt(c,16));
    for (const house of [...colors.keys()].sort()) {
      if (houseShades.has(house)) continue;
      const original=rgb(colors.get(house));
      const neighbors=[...borders.get(house)].filter(n=>houseShades.has(n)).map(n=>rgb(houseShades.get(n)));
      let shade=original, best=-1;
      for (const amount of [0,-.18,.22,-.33,.4,-.46]) {
        const candidate=original.map(v=>Math.round(v+(amount<0 ? v : 255-v)*amount));
        const distance=Math.min(...neighbors.map(([r,g,b])=>
          Math.hypot(candidate[0]-r,candidate[1]-g,candidate[2]-b)));
        if (distance>best) { shade=candidate; best=distance; }
        if (best>=79) break;
      }
      houseShades.set(house,"#"+shade.map(v=>v.toString(16).padStart(2,"0")).join(""));
    }
  }

  function assignProvinceColors() {
    chooseHouseShades();
    const colorFor = (id) => {
      const details = state.details.get(id);
      const houseColor = houseShades.get(details?.house) || details?.house_color;
      const houseName = details?.house;
      if (!houseName || houseName === "Unassigned") {
        return "rgba(220,220,220,0.25)";
      }
      const rgba = toRgba(houseColor, details?.politics?.rank ? 0.78 : 0.55);
      if (rgba) return rgba;
      let hash = 0;
      for (let i = 0; i < id.length; i += 1) {
        hash = (hash * 31 + id.charCodeAt(i)) >>> 0;
      }
      const base = palette[hash % palette.length];
      return base + "44";
    };
    state.colors.clear();
    for (const province of state.provinces.values()) {
      state.colors.set(province.id, colorFor(province.id));
    }
  }

  function applyLoadedData(data) {
    state.vertices = new Map();
    state.edges = new Map();
    houseShades.clear();
    landscapes.clear();
    landscapePixels=0;
    state.provinces = new Map();
    state.aspect = data?.aspect;
    state.islets = data?.islets || [];
    sound = !!data?.provinces?.[0]?.biome;

    (Array.isArray(data?.vertices) ? data.vertices : []).forEach((v) => {
      if (!v || typeof v.id !== "string") return;
      const x = Number(v.x);
      const y = Number(v.y);
      if (Number.isNaN(x) || Number.isNaN(y)) return;
      state.vertices.set(v.id, { id: v.id, x, y });
    });

    (Array.isArray(data?.edges) ? data.edges : []).forEach((e) => {
      if (!e || typeof e.id !== "string" || !Array.isArray(e.vertexIds)) return;
      const filtered = e.vertexIds.filter((vid) => state.vertices.has(vid));
      if (filtered.length < 2) return;
      state.edges.set(e.id, { id: e.id, vertexIds: filtered, shore:e.shore, feature:e.feature, blocked:e.blocked });
    });

    (Array.isArray(data?.provinces) ? data.provinces : []).forEach((p) => {
      if (!p || typeof p.id !== "string" || !Array.isArray(p.edgeIds)) return;
      const filtered = p.edgeIds.filter((eid) => state.edges.has(eid));
      if (!filtered.length) return;
      state.provinces.set(p.id, { id: p.id, name: p.name || p.id, edgeIds: filtered, biome:p.biome, pass:p.pass });
    });
    indexRoads();

    assignProvinceColors();
    draw();
  }

  let framed=false;
  document.addEventListener("low:locate",event=>{
    const pid=event.detail, town=state.provinces.get(pid);
    const point=ocean.get(pid)?.point || town?.labelPoint || (town && polygonCentroid(buildProvinceLoop(town.edgeIds).points));
    if(!point)return;
    const r=computeImageRect(), scale=Math.max(3,state.view.scale);
    state.view={scale,offset:{x:canvas.width/2-r.offsetX-point.x*r.width*scale,
                             y:canvas.height/2-r.offsetY-point.y*r.height*scale}};
    draw();
  });
  function frameDomain() {
    if (framed || !state.image || !canvas.width) return;
    const points=[];
    for (const p of state.provinces.values()) {
      if (state.details.get(p.id)?.owned) points.push(...buildProvinceLoop(p.edgeIds).points);
    }
    if (!points.length) return;
    const xs=points.map(p=>p.x),ys=points.map(p=>p.y),r=computeImageRect();
    const l=Math.min(...xs),t=Math.min(...ys),w=Math.max(...xs)-l,h=Math.max(...ys)-t;
    const scale=clamp(Math.min(canvas.width/(w*r.width),canvas.height/(h*r.height))*.72,1,5);
    state.view={scale,offset:{x:canvas.width/2-r.offsetX-(l+w/2)*r.width*scale,
                              y:canvas.height/2-r.offsetY-(t+h/2)*r.height*scale}};
    framed=true;
  }
  document.addEventListener("low:realm", event => {
    if (!event.detail.provinces) {
      const changed = state.selected !== event.detail.selected || marchPreview;
      state.selected = event.detail.selected;
      marchPreview = null;
      if (changed) scheduleMap();
      return;
    }
    ocean = new Map(JSON.parse(document.getElementById("ocean-data").textContent).map(s => [s.id,s]));
    vessels=JSON.parse(document.getElementById("vessel-data").textContent);
    state.selected = event.detail.selected;
    marchPreview = null;
    updateWagons();
    bannerLayer.replaceChildren(document.getElementById("banner-template").content.cloneNode(true));
    flags = [...bannerLayer.children].map(button => ({
      button, path:JSON.parse(button.dataset.path), progress:Number(button.dataset.progress)
    }));
    state.details = new Map(event.detail.provinces.map(p => [p.id,p]));
    showWater();
    home = event.detail.provinces.find(p=>p.owned)?.house;
    if (!perspective || !event.detail.provinces.some(p=>p.house===perspective)) perspective = home;
    updateKey();
    for (const province of state.provinces.values()) {
      const name = state.details.get(province.id)?.name;
      if (name) province.name = name;
    }
    assignProvinceColors();
    frameDomain();
    if (!tooltip.hidden) renderHover();
    draw();
  });
  document.addEventListener("low:mode", event => {
    state.mode = event.detail;
    hoverMetric = null;
    if (isHouseView()) perspective = home;
    updateKey();
    legend.hidden = state.mode !== "military";
    if (!tooltip.hidden) renderHover();
    draw();
  });
  async function loadMapData() {
    try {
      const response = await fetch("/api/map-data");
      if (!response.ok) throw new Error("Map unavailable");
      applyLoadedData(await response.json());
      frameDomain();
      draw();
      setStatus(state.provinces.size ? "" : "Open World → Map editor to draw your first province.");
    } catch (err) {
      setStatus("Could not load the map. Reopen the campaign.");
    }
  }

  function loadBackground(src) {
    return new Promise((resolve) => {
      state.image.object.onload = () => {
        state.image.loaded = true;
        resolve(true);
        draw();
      };
      state.image.object.onerror = () => {
        state.image.loaded = false;
        resolve(false);
        draw();
      };
      state.image.object.src = src;
    });
  }

  new ResizeObserver(draw).observe(canvas.parentElement);
  canvas.addEventListener("mousemove", handleProvinceHover);

  function orderAt(evt) {
    const rect = canvas.getBoundingClientRect();
    const province = findProvinceAt(screenToWorld({x:evt.clientX-rect.left, y:evt.clientY-rect.top}));
    if (province) document.dispatchEvent(new CustomEvent("low:destination", {detail:province.id}));
  }
  canvas.addEventListener("contextmenu", evt => evt.preventDefault());
  bannerLayer.addEventListener("contextmenu", evt => {
    evt.preventDefault();
    const button = evt.target.closest(".army-flag");
    if (button) document.dispatchEvent(new CustomEvent("low:destination", {detail:JSON.parse(button.dataset.path)[0]}));
  });
  canvas.addEventListener("mousedown", (evt) => {
    if (evt.button <= 2) {
      state.pan.start = {x:evt.clientX,y:evt.clientY};
      state.pan.active = true;
      bannerLayer.classList.add("panning");
      state.pan.last = { x: evt.clientX, y: evt.clientY };
      if (hoverTimer) {
        clearTimeout(hoverTimer);
        hoverTimer = null;
      }
      tooltip.hidden = true;
      hoverProvinceId = null;
    }
  });
  canvas.addEventListener("mousemove", (evt) => {
    if (!state.pan.active) return;
    const dx = evt.clientX - state.pan.last.x;
    const dy = evt.clientY - state.pan.last.y;
    state.pan.last = { x: evt.clientX, y: evt.clientY };
    panBy(dx, dy);
  });
  canvas.addEventListener("mouseup", evt => {
    if (!state.pan.active) return;
    state.pan.active = false;
    bannerLayer.classList.remove("panning");
    if (Math.hypot(evt.clientX-state.pan.start.x,evt.clientY-state.pan.start.y)<4) {
      if (evt.button === 0) handleProvinceClick(evt);
      if (evt.button === 2) orderAt(evt);
    }
  });
  let zoomFrame = 0, wheelPointer;
  function wheelZoom(evt) {
    evt.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const pos = { x: evt.clientX - rect.left, y: evt.clientY - rect.top };
    const factor = evt.deltaY < 0 ? 1.1 : 0.9;
    zoomAt(pos, factor);
    clearTimeout(zoomTimer);
    zoomTimer = setTimeout(() => {
      zoomTimer = 0;
      draw();
    }, 140);
    wheelPointer = evt.target === canvas ? evt : null;
    if (!zoomFrame) zoomFrame = requestAnimationFrame(() => {
      zoomFrame = 0;
      if (wheelPointer && !state.pan.active) handleProvinceHover(wheelPointer, false);
      wheelPointer = null;
      draw();
    });
  }
  canvas.addEventListener("wheel", wheelZoom);
  bannerLayer.addEventListener("wheel", wheelZoom);
  canvas.addEventListener("mouseleave", () => {
    wheelPointer = null;
    bannerLayer.classList.remove("panning");
    state.pan.active = false;
    if (hoverTimer) {
      clearTimeout(hoverTimer);
      hoverTimer = null;
    }
    hoverProvinceId = null;
    draw();
    tooltip.hidden = true;
    pointer = null;
  });

  loadBackground(DEFAULT_BACKGROUND_PATH).then(loadMapData);
});
