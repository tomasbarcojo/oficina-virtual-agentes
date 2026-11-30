"use strict";

// The map is a local visualization of the session snapshot. It never issues a session action.
const officeGeometry = {
  width: 1280,
  height: 724,
  project(x, y, z = 0) {
    return [550 + (x - y) * 31, 111 + (x + y) * 15 - z];
  },
};
const officeZoom = {min: .7, max: 3.5, step: .25};

const officeRooms = {
  pm: {area: [0, 0, 6.4, 6], door: [4.7, 6], sign: [2.65, .26, 62, "Despacho del PM"], colors: ["#947f69", "#c7ae88"]},
  team: {area: [6.4, 0, 9, 6], door: [11, 6], sign: [10.95, .26, 62, "Equipo del PM"], colors: ["#68817d", "#a3c8b7"]},
  lounge: {area: [15.4, 0, 6.6, 6], door: [18.8, 6], sign: [18.7, .26, 62, "Sala de estar"], colors: ["#938466", "#d0b591"]},
  studios: {area: [0, 9, 17.2, 7], door: [8.55, 9], sign: [4.2, 9.08, 19, "Puestos de trabajo"], colors: ["#66797e", "#a0bdc5"]},
  decisions: {area: [17.2, 9, 4.8, 7], door: [19.7, 9], sign: [20.4, 15.15, 19, "Decisiones"], colors: ["#8b785e", "#d6b77f"]},
};

const pmDesks = [[1.85, 2.88], [4.2, 1.62]];
const teamDesks = [1.28, 3.75].flatMap(y => [6.9, 8.94, 10.98, 13.02].map(x => [x, y]));
const studioDesks = [10.13, 12.57, 14.69].flatMap(y => [1.0, 3.65, 6.3, 9.25, 11.9, 14.55].map(x => [x, y]));
const deskSeat = ([x, y]) => [x + .79, y + 1.12];
const spacedSeats = desks => [...desks.filter((_, i) => i % 2 === 0), ...desks.filter((_, i) => i % 2 !== 0)].map(deskSeat);
const loungeSofas = [
  [16.05, 1.42, 2, "#ab7b70"],
  [19.16, 1.42, 2, "#9b786f"],
  [16.16, 3.63, 1, "#a17f71"],
  [20.03, 4.31, 1, "#97786b"],
];
const loungeSeats = [0, 1].flatMap(i => loungeSofas
  .filter(([, , seats]) => i < seats)
  .map(([x, y]) => [x + .66 + i * 1.25, y + .89]));

function drawOffice(canvas) {
  const {width, height, project} = officeGeometry;
  const context = canvas.getContext("2d");
  if (!context) return;
  canvas.width = width * 2;
  canvas.height = height * 2;
  context.scale(2, 2);

  function polygon(points, fill, stroke) {
    context.beginPath();
    points.forEach(([x, y], i) => {
      if (i === 0) context.moveTo(x, y);
      else context.lineTo(x, y);
    });
    context.closePath();
    if (fill) {
      context.fillStyle = fill;
      context.fill();
    }
    if (stroke) {
      context.strokeStyle = stroke;
      context.lineWidth = .8;
      context.stroke();
    }
  }

  function surface(x, y, w, d, z = 0, color, edge) {
    polygon([project(x, y, z), project(x + w, y, z), project(x + w, y + d, z), project(x, y + d, z)], color, edge);
  }

  function block(x, y, w, d, h, top, front, side, z = 0) {
    polygon([project(x + w, y, z), project(x + w, y + d, z), project(x + w, y + d, z + h), project(x + w, y, z + h)], side);
    polygon([project(x, y + d, z), project(x + w, y + d, z), project(x + w, y + d, z + h), project(x, y + d, z + h)], front);
    surface(x, y, w, d, z + h, top);
  }

  function tileRoom(room, accent) {
    const [x, y, w, d] = room;
    surface(x, y, w, d, 0, accent);
    for (let row = 0; row < d; row += .48) {
      for (let column = 0; column < w; column += 1.64) {
        const tint = (Math.round(row / .48) * 13 + Math.round(column / 1.64) * 7) % 17;
        surface(x + column, y + row, Math.min(1.64, w - column), Math.min(.48, d - row), 0,
          tint > 11 ? "#edd6b31a" : tint < 4 ? "#21323716" : null, "#253c4218");
      }
    }
    surface(x + .08, y + .08, w - .16, d - .16, 0, null, "#f4dec446");
  }

  function shadow(x, y, w, d, opacity = .25) {
    const [px, py] = project(x + w / 2 + .15, y + d / 2 + .16);
    context.save();
    context.translate(px, py);
    context.scale(w * 30, d * 12);
    const shade = context.createRadialGradient(0, 0, .18, 0, 0, 1);
    shade.addColorStop(0, `rgba(18,33,36,${opacity})`);
    shade.addColorStop(1, "rgba(18,33,36,0)");
    context.fillStyle = shade;
    context.fillRect(-1, -1, 2, 2);
    context.restore();
  }

  function rearPanel(x, width, bottom, height, color, edge) {
    const y = .24;
    polygon([project(x, y, bottom), project(x + width, y, bottom),
      project(x + width, y, bottom + height), project(x, y, bottom + height)], color, edge);
  }

  function plant(x, y, size = .42) {
    shadow(x, y, size, size, .33);
    block(x, y, size, size, 7, "#d4a77f", "#8d6a59", "#6c584d");
    block(x + .07, y + .06, size * .76, size * .76, 14, "#91a97b", "#63876e", "#426a59", 6);
    block(x + .12, y + .09, size * .46, size * .5, 24, "#b1c091", "#779b79", "#4e7964", 5);
  }

  function chair(x, y, color = "#86a6a0") {
    block(x + .21, y + .19, .13, .13, 9, "#52666b", "#374d55", "#283b43");
    block(x, y, .55, .49, 4, color, "#42606a", "#364b56", 8);
    block(x, y + .38, .55, .13, 13, color, "#57787d", "#40585d", 10);
  }

  function desk(x, y, kind = "work") {
    const dark = kind === "pm";
    shadow(x, y, 1.67, 1.44, .33);
    for (const leg of [x + .12, x + 1.46]) {
      block(leg, y + .09, .12, .60, 18, "#756255", "#584c43", "#3d403d");
    }
    block(x + .01, y, 1.65, .71, 3, dark ? "#dfb285" : "#efd1a5", "#b59070", "#957c65", 18);
    block(x + .83, y + .19, .37, .24, 2, "#86968f", "#506666", "#49575a", 21);
    block(x + .96, y + .22, .08, .075, 8, "#b1c0b4", "#5b6d70", "#44575d", 23);
    block(x + .70, y + .16, .58, .105, 13, "#c4d2ca", "#40585e", "#304752", 28);
    polygon([project(x + .74, y + .268, 30), project(x + 1.23, y + .268, 30),
      project(x + 1.23, y + .268, 39), project(x + .74, y + .268, 39)], "#82b3ad");
    surface(x + .72, y + .48, .46, .135, 22, "#667c78");
    surface(x + .21, y + .32, .31, .25, 22, "#efdfbb", "#bb9b79");
    chair(x + .52, y + .90, dark ? "#c79776" : "#80a29f");
  }

  function sofa(x, y, seats, color) {
    const width = 1.33 + 1.25 * (seats - 1);
    shadow(x, y, width, 1.1, .34);
    block(x, y, width, 1, 10, color, "#6d5550", "#58484a");
    block(x, y, width, .28, 24, "#cd9b7c", color, "#805e55");
    for (let i = 0; i < seats; i++) {
      block(x + .16 + i * 1.25, y + .38, 1.01, .5, 3, i ? "#dea487" : "#edb493", "#b58874", "#8b665d", 10);
    }
    for (const arm of [x, x + width - .15]) {
      block(arm, y + .24, .15, .77, 7, "#c69781", "#a67e70", "#865e57", 10);
    }
  }

  function bookcase(x, y, width) {
    block(x, y, width, .49, 36, "#c7aa88", "#5d5148", "#775f4d");
    for (const shelf of [4, 16, 28]) {
      const books = ["#aab791", "#cc9b73", "#6a959a", "#dbbc91"];
      books.forEach((color, i) => {
        block(x + .09 + i * width / 5, y + .43, width / 6, .08, 7 + i % 2, color, color, "#455450", shelf);
      });
      block(x, y + .02, width, .55, 2, "#cea883", "#aa8a6d", "#94765f", shelf + 9);
    }
  }

  function doorway(room) {
    const [x, y, w] = room.area;
    const [dx, dy] = room.door;
    const gap = 1.45;
    for (const [left, right] of [[x, dx - gap / 2], [dx + gap / 2, x + w]]) {
      block(left, dy - .085, right - left, .17, 8, "#c5ba9d", "#71858a", "#526b71");
    }
    surface(dx - gap / 2, dy - .31, gap, .62, 1, "#c8b499", "#e2ceaf");
    for (const post of [dx - gap / 2 - .10, dx + gap / 2]) {
      block(post, dy - .09, .11, .19, 29, "#ced4c2", "#7b9794", "#5d7275");
    }
  }

  function plaque(x, y, z, name, accent) {
    const [px, py] = project(x, y, z);
    context.font = "650 13px system-ui, sans-serif";
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.letterSpacing = ".2px";
    const w = context.measureText(name).width + 20;
    context.beginPath();
    context.roundRect(px - w / 2, py - 11, w, 22, 5);
    context.fillStyle = "#253b43";
    context.fill();
    context.strokeStyle = accent;
    context.stroke();
    context.fillStyle = "#f2e9d7";
    context.fillText(name, px, py);
    context.letterSpacing = "0px";
  }

  const windows = [[.56, 1.82], [3.86, 1.94], [7.24, 2.35], [10.11, 2.08], [12.76, 1.94], [16.23, 1.99], [19.11, 2.22]];

  // The base and the open front let the taller rear facade read as a cutaway.
  surface(.54, .78, 22.04, 16.05, -22, "#0f2025a6");
  block(0, 0, 22, 16, 18, "#718383", "#354b52", "#425960", -18);
  block(0, 0, 22, 16, 3, "#90a09a", "#637975", "#536b71", -3);
  for (const room of Object.values(officeRooms)) tileRoom(room.area, room.colors[0]);
  tileRoom([0, 6, 22, 3], "#8f9181");
  surface(.16, 7.47, 21.7, .06, 1, "#e0d7bc");
  for (let x = .3; x < 22; x += 1.03) surface(x, 7.2, .35, .065, 1, "#dad5be80");
  surface(0, 6.7, 1, 1.58, 1, "#bbaf95", "#ded0ae");
  surface(21, 6.7, 1, 1.58, 1, "#bbaf95", "#ded0ae");

  surface(0, .2, 22, 1.25, 0, "#263b3e27");
  for (const [x, w] of windows) {
    const ray = context.createLinearGradient(...project(x, .25), ...project(x + 1, 4.4));
    ray.addColorStop(0, "#f9e2ab65");
    ray.addColorStop(1, "#f9e2ab00");
    polygon([project(x, .22), project(x + w, .22), project(x + w + .7, 4.4), project(x + .78, 4.4)], ray);
  }
  for (const x of [6.4, 15.4]) surface(x, .24, .86, 5.62, 1, "#223d422b");
  surface(17.2, 9.08, .6, 6.9, 1, "#2c383b38");

  block(0, 0, 22, .22, 83, "#d5c6a9", "#91a6a1", "#5c777b");
  rearPanel(0, 22, 4, 17, "#81978f");
  rearPanel(0, 22, 4, 2, "#b8b69d");
  rearPanel(0, 22, 76, 3, "#abc0af");
  for (const [x, w] of windows) {
    rearPanel(x - .075, w + .15, 22, 50, "#e4d9bd");
    const glass = context.createLinearGradient(...project(x, .24, 68), ...project(x, .24, 24));
    glass.addColorStop(0, "#527b87");
    glass.addColorStop(.54, "#88acac");
    glass.addColorStop(1, "#b9cabc");
    rearPanel(x, w, 25, 44, glass);
    rearPanel(x, w, 36, 1.1, "#eaf2d97d");
    rearPanel(x + .19, .13, 27, 41, "#e0e8d780");
    rearPanel(x + w / 2 - .037, .074, 25, 44, "#dbd8bf");
    block(x - .10, .18, w + .20, .34, 2.6, "#dfcfaa", "#b0aa90", "#8b998d", 22);
  }
  block(0, 0, .19, 3.93, 78, "#d5c6a9", "#8daba5", "#607c80");
  block(0, 3.93, .19, 2.06, 30, "#c4ba9d", "#7c9995", "#58757c");
  for (const x of [6.4, 15.4]) {
    block(x - .09, .21, .18, 2.65, 67, "#cfc1a6", "#849d95", "#6c8b89");
    block(x - .09, 2.86, .18, 3.09, 29, "#c6bdab", "#799590", "#64838a");
    block(x - .075, 3.02, .15, 2.77, 24, "#c3d6c5a6", "#a8c5be8a", "#9cc3bf58", 29);
    block(x - .09, 3.02, .18, 2.77, 2, "#d8dbbc", "#839e93", "#5d8084", 53);
  }
  block(17.11, 9.07, .18, 6.91, 22, "#d3c6a5", "#9a9f8a", "#6c847f");
  for (const room of Object.values(officeRooms)) doorway(room);

  surface(1.18, 2.65, 3.56, 2.75, 1, "#768d79", "#c6c6a2");
  surface(1.30, 2.77, 3.32, 2.51, 1, null, "#ccd0aa8c");
  surface(16.08, 1.08, 5.03, 3.86, 1, "#83775d", "#c6ae89");
  surface(16.21, 1.21, 4.77, 3.60, 1, null, "#d5bc9391");
  surface(17.78, 10.55, 3.57, 3.52, 1, "#8b795d", "#caad82");

  const furniture = [
    ...pmDesks.map(([x, y]) => [x, y, () => desk(x, y, "pm")]),
    [.45, 1.23, () => bookcase(.45, 1.23, 1.23)],
    ...loungeSofas.map(([x, y, seats, color]) => [x, y, () => sofa(x, y, seats, color)]),
    [18.37, 2.94, () => {
      shadow(18.37, 2.94, 1.45, .65);
      block(18.5, 3.03, 1.16, .43, 7, "#77736a", "#575348", "#4e5048");
      block(18.37, 2.94, 1.45, .65, 3, "#d3b288", "#a28969", "#897858", 7);
      block(19.2, 3.1, .19, .15, 4, "#f1d9ab", "#c19a78", "#a17d68", 10);
    }],
    [20.91, 3.65, () => bookcase(20.91, 3.65, .88)],
    [18.05, 13.49, () => block(18.05, 13.49, 2.86, .91, 23, "#deb88a", "#ac8365", "#8f6d54")],
    [18.52, 13.64, () => block(18.52, 13.64, .65, .17, 14, "#c1d2bd", "#53696c", "#3e5059", 23)],
    ...teamDesks.map(([x, y]) => [x, y, () => desk(x, y)]),
    ...studioDesks.map(([x, y]) => [x, y, () => desk(x, y)]),
    ...[[.62, 4.88], [5.53, .66], [14.67, 4.86], [15.93, .52], [21.42, 5.29], [.38, 12.24],
      [16.49, 15.29], [21.22, 14.5]].map(([x, y]) => [x, y, () => plant(x, y, .51)]),
  ];
  furniture.sort((a, b) => a[0] + a[1] - b[0] - b[1]).forEach(([, , draw]) => draw());
  for (const room of Object.values(officeRooms)) plaque(...room.sign, room.colors[1]);
}

function officeRoute(from, destination, previousZone, nextZone) {
  if (previousZone === nextZone && previousZone !== "corridor") return [from, destination];
  const corridor = from[1] > 6 && from[1] < 9;
  const path = [from];
  if (!corridor && officeRooms[previousZone]) {
    const [x, y] = officeRooms[previousZone].door;
    const approach = y === 6 ? 5.54 : 9.53;
    path.push([from[0], approach], [x, approach], [x, 7.5]);
  } else {
    path.push([from[0], 7.5]);
  }
  const [x, y] = officeRooms[nextZone].door;
  const approach = y === 6 ? 5.54 : 9.53;
  path.push([x, 7.5], [x, approach], [destination[0], approach], destination);
  return path;
}

function walkBetween(points, progress) {
  if (progress >= 1) return points.at(-1);
  const lengths = points.slice(1).map((point, index) => Math.hypot(point[0] - points[index][0], point[1] - points[index][1]));
  let distance = progress * lengths.reduce((total, length) => total + length, 0);
  for (let i = 0; i < lengths.length; i++) {
    if (lengths[i] > 0 && distance <= lengths[i]) {
      const [x, y] = points[i];
      const [nx, ny] = points[i + 1];
      const mix = distance / lengths[i];
      return [x + (nx - x) * mix, y + (ny - y) * mix];
    }
    distance -= lengths[i];
  }
  return points.at(-1);
}

function paintOfficeAvatar(canvas, id, status, pose, stride = 0) {
  const context = canvas.getContext("2d");
  if (!context) return;
  context.clearRect(0, 0, canvas.width, canvas.height);
  const seed = [...id].reduce((sum, char) => ((sum * 33) + char.charCodeAt(0)) >>> 0, 5381);
  const skin = ["#e5b891", "#ad765a", "#875443", "#efc8a5"][seed % 4];
  const coat = ["#e1a185", "#88b9a1", "#8fb9ca", "#d8aa60", "#a99bc2", "#bf8476"][seed % 6];
  const hair = ["#443331", "#704e39", "#2b3540", "#856442"][Math.floor(seed / 17) % 4];
  const paint = (color, x, y, w, h) => {
    context.fillStyle = color;
    context.fillRect(x, y, w, h);
  };
  if (pose === "seated") {
    paint("#18323a58", 3, 31, 22, 3);
    paint("#4b6b70", 5, 19, 4, 10);
    paint("#5c8381", 5, 27, 12, 3);
    paint("#334b57", 9, 24, 12, 4);
    paint("#293c49", 17, 27, 4, 5);
    paint("#23333c", 18, 31, 6, 2);
    paint(coat, 8, 17, 10, 9);
    paint("#e0d3af", 15, 18, 2, 4);
    paint(coat, 16, 20, 7, 3);
    paint(skin, 22, 19, 3, 3);
    paint(hair, 7, 8, 13, 11);
    paint(hair, 9, 6, 10, 4);
    paint(skin, 13, 11, 8, 8);
    paint(skin, 19, 14, 3, 3);
    paint("#303b40", 18, 13, 2, 2);
    return;
  }
  const moving = pose === "walking";
  const resting = pose === "resting";
  const headOffset = resting ? 4 : 0;
  if (resting) {
    paint(coat, 6, 19, 15, 9);
    paint("#e5d7b0", 12, 20, 2, 4);
    paint("#344b58", 6, 26, 15, 4);
    paint("#293f4a", 6, 29, 4, 3);
    paint("#293f4a", 17, 29, 4, 3);
    paint("#22363d", 5, 32, 5, 2);
    paint("#22363d", 17, 32, 5, 2);
    paint(coat, 4, 21, 4, 6);
    paint(coat, 19, 21, 4, 6);
    paint(skin, 6, 25, 4, 3);
    paint(skin, 17, 25, 4, 3);
  } else {
    paint("#1c333a64", 3, 31, 21, 3);
    paint("#2e454f", 7, 24, 12, 6);
    paint("#233742", 7 + (moving ? stride : 0), 29, 4, 4);
    paint("#233742", 15 - (moving ? stride : 0), 29, 4, 4);
    paint(coat, 6, 16, 14, 10);
    paint("#e5d7b0", 12, 16, 2, 5);
    paint(coat, 3, 18, 4, 7);
    paint(skin, 3, 23, 3, 3);
    paint(coat, 19, status === "waiting" && !moving ? 13 : 18, 4, 7);
    paint(skin, 21, status === "waiting" && !moving ? 10 : 23, 3, 3);
  }
  paint(hair, 6, 4 + headOffset, 14, 12);
  paint(hair, 8, 2 + headOffset, 10, 3);
  paint(skin, 7, 8 + headOffset, 12, 9);
  paint("#2c363c", 9, 11 + headOffset, 2, 2);
  paint("#2c363c", 15, 11 + headOffset, 2, 2);
  paint("#bb7771", 12, 15 + headOffset, 3, 1);
}

function officePositions(agents, leaderId, previous) {
  const spots = {
    pm: pmDesks.map(deskSeat),
    team: spacedSeats(teamDesks),
    studios: spacedSeats(studioDesks),
    lounge: [[17.91, 3.8], [18.7, 4.75], [20.25, 3.32], [17.18, 5.18], [19.83, 5.55]],
    decisions: [[18.2, 12.15], [20.55, 11.45], [19.45, 10.3], [20.7, 13], [18.1, 10.4]],
  };
  const nextSlot = Object.fromEntries(Object.keys(spots).map(zone => [zone, 0]));
  const sorted = [...agents].sort((a, b) => Number(a.status === "closed") - Number(b.status === "closed")
    || Number(b.id === leaderId) - Number(a.id === leaderId) || a.id.localeCompare(b.id));
  const reservedSeats = new Map();
  for (const agent of sorted) {
    const seat = previous?.get(agent.id)?.destination;
    if (agent.status === "idle" && loungeSeats.includes(seat)) reservedSeats.set(agent.id, seat);
  }
  const occupiedSeats = new Set(reservedSeats.values());
  const freeSeats = loungeSeats.filter(seat => !occupiedSeats.has(seat));
  return new Map(sorted.map(agent => {
    if (agent.status === "idle") {
      const seat = reservedSeats.get(agent.id) || freeSeats.shift();
      if (seat) return [agent.id, {zone: "lounge", location: seat, pose: "resting"}];
    }
    const zone = agent.status === "waiting" ? "decisions"
      : agent.status !== "working" ? "lounge"
      : agent.id === leaderId || agent.role === "lead" ? "pm"
      : agent.parent && agent.parent === leaderId ? "team" : "studios";
    const index = nextSlot[zone]++;
    const points = spots[zone];
    const [x, y] = points[index % points.length];
    const extra = Math.floor(index / points.length);
    const [left, top, width, depth] = officeRooms[zone].area;
    const location = [
      Math.min(left + width - .32, x + .30 * (extra % 3)),
      Math.min(top + depth - .30, y + .37 * Math.floor((extra + 1) / 2)),
    ];
    return [agent.id, {zone, location, pose: agent.status === "working" && extra === 0 ? "seated" : "standing"}];
  }));
}

class OfficeMap {
  constructor(viewport, stage, locate, openChat, onZoom) {
    this.viewport = viewport;
    this.stage = stage;
    this.locate = locate;
    this.openChat = openChat;
    this.onZoom = onZoom;
    this.agents = new Map();
    this.zoom = 1;
    this.frame = 0;
    this.locatorSignature = "";
    this.motion = window.matchMedia("(prefers-reduced-motion: reduce)");
    drawOffice(stage.querySelector("canvas"));
    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(viewport);
    this.bindPan();
    this.bindZoom();
    locate.addEventListener("change", () => {
      const agent = this.agents.get(locate.value);
      if (agent) this.centerOn(agent);
    });
    this.motion.addEventListener("change", () => this.animate(performance.now()));
  }

  resize({reset = false, point, from = point} = {}) {
    const {viewport, stage} = this;
    const previousWidth = stage.offsetWidth;
    const previousHeight = stage.offsetHeight;
    const viewWidth = viewport.offsetWidth;
    const viewHeight = viewport.clientHeight;
    const source = from || {x: (this.viewportWidth || viewWidth) / 2, y: (this.viewportHeight || viewHeight) / 2};
    const target = point || {x: viewWidth / 2, y: viewHeight / 2};
    const worldX = previousWidth ? (viewport.scrollLeft + source.x - stage.offsetLeft) / previousWidth : .5;
    const worldY = previousHeight ? (viewport.scrollTop + source.y - stage.offsetTop) / previousHeight : .45;
    const baseWidth = Math.max(690, viewWidth);
    const width = Math.round(baseWidth * this.zoom);
    const height = Math.round(width * officeGeometry.height / officeGeometry.width);
    if (width === previousWidth && !reset && !point && this.viewportWidth === viewWidth && this.viewportHeight === viewHeight) return;
    this.viewportWidth = viewWidth;
    this.viewportHeight = viewHeight;
    stage.style.width = `${width}px`;
    stage.style.height = `${height}px`;
    const baseSpriteSize = Math.max(33, Math.min(53, baseWidth / 25));
    stage.style.setProperty("--sprite-size", `${Math.round(Math.max(33, baseSpriteSize * this.zoom))}px`);
    viewport.scrollLeft = (reset ? .5 : worldX) * width + stage.offsetLeft - target.x;
    viewport.scrollTop = (reset ? .45 : worldY) * height + stage.offsetTop - target.y;
  }

  setZoom(zoom, options) {
    this.zoom = Math.max(officeZoom.min, Math.min(officeZoom.max, zoom));
    this.resize(options);
    this.onZoom(this.zoom);
  }

  bindZoom() {
    const localPoint = (x, y) => {
      const bounds = this.viewport.getBoundingClientRect();
      return {x: x - bounds.left, y: y - bounds.top};
    };
    this.viewport.addEventListener("wheel", event => {
      if (!event.deltaY) return;
      event.preventDefault();
      const units = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? this.viewport.clientHeight : 1;
      const delta = Math.max(-160, Math.min(160, event.deltaY * units));
      this.setZoom(this.zoom * Math.exp(-delta * .0018), {point: localPoint(event.clientX, event.clientY)});
    }, {passive: false});

    let previousPinch = null;
    const pinch = touches => {
      const a = touches[0];
      const b = touches[1];
      return {
        point: localPoint((a.clientX + b.clientX) / 2, (a.clientY + b.clientY) / 2),
        distance: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY),
      };
    };
    this.viewport.addEventListener("touchstart", event => {
      if (event.targetTouches.length !== 2) return;
      event.preventDefault();
      previousPinch = pinch(event.targetTouches);
    }, {passive: false});
    this.viewport.addEventListener("touchmove", event => {
      if (!previousPinch || event.targetTouches.length !== 2) return;
      event.preventDefault();
      const next = pinch(event.targetTouches);
      if (previousPinch.distance > 0) {
        this.setZoom(this.zoom * next.distance / previousPinch.distance, {point: next.point, from: previousPinch.point});
      }
      previousPinch = next;
    }, {passive: false});
    for (const type of ["touchend", "touchcancel"]) {
      this.viewport.addEventListener(type, () => { previousPinch = null; });
    }
  }

  bindPan() {
    let drag = null;
    this.viewport.addEventListener("pointerdown", event => {
      if (event.pointerType !== "mouse" || event.button !== 0 || event.target.closest("button") || event.target === this.viewport) return;
      drag = {id: event.pointerId, x: event.clientX, y: event.clientY, left: this.viewport.scrollLeft, top: this.viewport.scrollTop};
    });
    this.viewport.addEventListener("pointermove", event => {
      if (!drag || drag.id !== event.pointerId) return;
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      if (!this.viewport.hasPointerCapture(drag.id)) {
        if (Math.abs(dx) + Math.abs(dy) < 5) return;
        this.viewport.setPointerCapture(drag.id);
        this.viewport.dataset.dragging = "true";
      }
      this.viewport.scrollLeft = drag.left - dx;
      this.viewport.scrollTop = drag.top - dy;
    });
    const end = () => {
      drag = null;
      delete this.viewport.dataset.dragging;
    };
    for (const event of ["pointerup", "pointercancel", "lostpointercapture"]) this.viewport.addEventListener(event, end);
    this.viewport.addEventListener("pointerleave", () => {
      if (drag && !this.viewport.hasPointerCapture(drag.id)) end();
    });
  }

  createAgent(agent) {
    const button = element("button", "map-agent");
    button.type = "button";
    button.dataset.agent = agent.id;
    const sprite = element("canvas", "map-avatar");
    sprite.width = 27;
    sprite.height = 35;
    sprite.setAttribute("aria-hidden", "true");
    const nameplate = element("span", "map-nameplate");
    const dot = element("i", "dot");
    dot.setAttribute("aria-hidden", "true");
    const name = element("span", "map-agent-name");
    const clock = element("span", "work-clock");
    clock.title = "Tiempo estimado del tramo de trabajo actual";
    const runtime = element("span", "map-runtime");
    nameplate.append(dot, name, clock, runtime);
    const bubble = element("span", "map-speech");
    const bubbleText = element("span", "map-speech-text");
    bubble.append(bubbleText);
    button.append(bubble, sprite, nameplate);
    button.addEventListener("click", () => this.openChat(agent.id));
    this.stage.append(button);
    return {button, sprite, name, clock, dot, bubble, bubbleText, runtime, status: "", location: null};
  }

  sync(allAgents, visible, leaderId) {
    const visibleIds = new Set(visible.map(agent => agent.id));
    const roster = allAgents.filter(agent => agent.status !== "closed" || visibleIds.has(agent.id));
    const positions = officePositions(roster, leaderId, this.agents);
    for (const [id, item] of this.agents) {
      if (positions.has(id)) continue;
      item.button.remove();
      this.agents.delete(id);
    }
    const now = performance.now();
    for (const agent of roster) {
      let item = this.agents.get(agent.id);
      const {zone, location, pose} = positions.get(agent.id);
      if (!item) {
        item = this.createAgent(agent);
        this.agents.set(agent.id, item);
        item.location = location;
        this.paintPosition(item);
      } else if (item.destination[0] !== location[0] || item.destination[1] !== location[1]) {
        this.move(item, location, zone, now);
      }
      item.destination = location;
      item.arrivalPose = pose;
      item.button.hidden = !visibleIds.has(agent.id);
      this.updateAgent(item, agent, leaderId);
    }
    this.updateLocator(visible);
    if (!this.frame && [...this.agents.values()].some(item => item.path)) {
      this.frame = requestAnimationFrame(time => this.animate(time));
    }
  }

  updateAgent(item, agent, leaderId) {
    const name = agent.id === leaderId ? `PM · ${agent.name}` : agent.name;
    const execution = agent.execution || {};
    const background = (execution.jobs || []).find(job => job.state === "running");
    const currentTool = agent.status === "working" ? (execution.foreground || []).at(-1) : null;
    const dependency = (agent.teamTasks || []).find(task => task.dependencies.length);
    const activity = currentTool?.label || (background ? `En segundo plano · ${background.label}` : "")
      || (dependency ? `Espera · ${dependency.dependencies[0]}` : "") || execution.reportedWait || agent.activity || labels[agent.status];
    // Hung sessions (pane gone) and silent ones (20+ min without writing) speak up on the plan.
    const warning = agent.status === "stale" ? "Colgada: su panel ya no existe"
      : agent.silentFor ? `Sin movimiento hace ${since(agent.silentFor)}` : "";
    // agent.busy (office.js) also covers a sent message the server does not report as "working" yet.
    const busy = agent.busy;
    const queuedNote = agent.queued?.length ? `${agent.queued.length} en cola · ` : "";
    const clockSince = agent.status === "working" ? agent.workingSince : busy?.since;
    item.name.textContent = name;
    const runtime = agent.runtime;
    const runtimeLabel = [modelLabel(runtime?.model), runtime?.effort].filter(Boolean).join(" · ");
    const runtimeDetails = [runtime?.model ? `Modelo ${runtime.model}` : "",
      runtime?.effort ? `Effort ${runtime.effort}` : ""].filter(Boolean).join(" · ");
    const runtimeSource = runtime?.source === "configured" ? "Configuración" : "Último uso";
    item.runtime.textContent = runtimeLabel;
    item.runtime.hidden = !runtimeLabel;
    item.button.title = runtimeDetails ? `${name} · ${activity}\n${runtimeSource} · ${runtimeDetails}` : `${name} · ${activity}`;
    item.button.setAttribute("aria-label", `Abrir chat de ${name}. ${labels[agent.status]}. ${activity}${runtimeDetails ? `. ${runtimeSource}. ${runtimeDetails}` : ""}`);
    item.dot.className = `dot ${busy ? "working" : agent.status}`;
    item.button.toggleAttribute("data-busy", Boolean(busy));
    item.button.dataset.status = agent.status;
    item.button.toggleAttribute("data-alert", Boolean(warning));
    item.clock.hidden = !((busy || agent.status === "working") && clockSince > 0);
    if (item.clock.hidden) delete item.clock.dataset.workingSince;
    else item.clock.dataset.workingSince = clockSince;
    item.bubble.hidden = !busy && agent.status !== "working" && agent.status !== "waiting" && !background && !dependency && !execution.reportedWait && !warning;
    item.bubbleText.textContent = warning || (agent.status === "waiting" ? "Necesito tu decisión"
      : busy && agent.status !== "working" ? busy.label : queuedNote + activity);
    const pose = item.path ? "walking" : item.arrivalPose;
    if (item.status !== agent.status || item.pose !== pose) {
      item.status = agent.status;
      this.paintAvatar(item, agent.id, pose);
    }
  }

  paintAvatar(item, id, pose, stride) {
    item.pose = pose;
    item.button.dataset.pose = pose;
    paintOfficeAvatar(item.sprite, id, item.status, pose, stride);
  }

  updateLocator(visible) {
    const signature = JSON.stringify(visible.map(agent => [agent.id, agent.name]));
    if (signature === this.locatorSignature) return;
    this.locatorSignature = signature;
    const selected = this.locate.value;
    const options = visible.map(agent => new Option(agent.name, agent.id));
    this.locate.replaceChildren(new Option("Ir a una sesión…", ""), ...options);
    this.locate.value = visible.some(agent => agent.id === selected) ? selected : "";
    this.locate.disabled = !options.length;
  }

  move(item, destination, nextZone, now) {
    if (this.motion.matches) {
      item.location = destination;
      item.path = null;
      delete item.button.dataset.moving;
      this.paintPosition(item);
      return;
    }
    const actualZone = Object.entries(officeRooms).find(([, room]) => {
      const [x, y, w, d] = room.area;
      return item.location[0] >= x && item.location[0] <= x + w && item.location[1] >= y && item.location[1] <= y + d;
    })?.[0] || "corridor";
    item.path = officeRoute(item.location, destination, actualZone, nextZone);
    item.startedAt = now;
    const distance = item.path.slice(1).reduce((sum, point, i) =>
      sum + Math.hypot(point[0] - item.path[i][0], point[1] - item.path[i][1]), 0);
    item.duration = Math.max(420, Math.min(4200, distance * 175));
    item.stride = null;
    item.button.dataset.moving = "true";
  }

  paintPosition(item) {
    const [x, y] = item.location;
    const pixels = officeGeometry.project(x, y);
    item.button.style.left = `${pixels[0] * 100 / officeGeometry.width}%`;
    item.button.style.top = `${pixels[1] * 100 / officeGeometry.height}%`;
    item.button.style.zIndex = String(30 + Math.round((x + y) * 3));
  }

  animate(time) {
    if (this.frame) cancelAnimationFrame(this.frame);
    this.frame = 0;
    let moving = false;
    for (const [id, item] of this.agents) {
      if (!item.path) continue;
      const progress = this.motion.matches ? 1 : Math.min(1, (time - item.startedAt) / item.duration);
      item.location = walkBetween(item.path, progress);
      this.paintPosition(item);
      if (progress < 1) {
        moving = true;
        const stride = Math.floor((time - item.startedAt) / 130) % 2 ? 1 : -1;
        if (stride !== item.stride) this.paintAvatar(item, id, "walking", stride);
        item.stride = stride;
      } else {
        item.path = null;
        delete item.button.dataset.moving;
        this.paintAvatar(item, id, item.arrivalPose);
      }
    }
    if (moving) this.frame = requestAnimationFrame(next => this.animate(next));
  }

  centerOn(item) {
    const [x, y] = officeGeometry.project(...item.location);
    this.viewport.scrollTo({
      left: x * this.stage.offsetWidth / officeGeometry.width + this.stage.offsetLeft - this.viewport.clientWidth / 2,
      top: y * this.stage.offsetHeight / officeGeometry.height + this.stage.offsetTop - this.viewport.clientHeight / 2,
      behavior: this.motion.matches ? "auto" : "smooth",
    });
    item.button.focus({preventScroll: true});
  }
}
