const light = "rgba(242, 246, 252, .62)";
const shadow = "rgba(9, 13, 20, .55)";

// The 589 × 1280 TikTok reference shows the video up to the opaque navigation at y = 1169.
const tiktokViewport = { width: 589, height: 1169 };
const tiktokShapes = [
  // Time, connection, battery, and feed tabs.
  [59, 35, 63, 16, 4], [417, 35, 29, 19, 4], [458, 34, 27, 18, 5], [496, 34, 43, 20, 5],
  [75, 107, 94, 12, 4], [188, 107, 62, 12, 4], [275, 107, 83, 12, 4],
  [380, 107, 45, 12, 4], [443, 106, 69, 14, 4], [463, 137, 31, 3, 1.5],

  // Profile, counts under the right-rail actions, and audio disc.
  [519, 589, 58, 58], [534, 633, 28, 28],
  [525, 740, 46, 11, 3], [533, 828, 30, 11, 3], [533, 916, 30, 11, 3],
  [533, 1005, 30, 11, 3], [520, 1048, 56, 56],

  // Username, caption rows, and search suggestion.
  [17, 1031, 188, 14, 4], [17, 1065, 399, 12, 4], [17, 1092, 430, 12, 4],
  [43, 1139, 238, 11, 4],
];
const tiktokIcons = [
  "M22 109q0-5 5-5h21q5 0 5 5v13q0 5-5 5H27q-5 0-5-5Zm12-12 4 7 5-7m-15 18h18",
  "M133 34l13 17m-12-4q4 5 8 1m-11-5q0 7 6 9m7-17v10",
  "M564 125l-8-8m3-7a10.5 10.5 0 1 0-21 0 10.5 10.5 0 1 0 21 0Z",
  "M563 537a15 15 0 1 0-30 0 15 15 0 1 0 30 0Zm-20 0h1m8 0h1",
  "M542 647h12m-6-6v12",
  "M548 729c-8-8-18-15-18-24 0-9 11-13 18-5 7-8 18-4 18 5 0 9-10 16-18 24Z",
  "M566 799c0-9-8-16-18-16s-18 7-18 16 8 16 18 16h3l9 4-2-6q8-5 8-14Zm-26 0h1m7 0h1m7 0h1",
  "M535 901v-25q0-3 3-3h20q3 0 3 3v25l-13-8Z",
  "M532 990c0-13 7-20 18-21v-8l14 15-14 15v-8q-11 0-18 7Z",
  "M35 1153l-5-5m2-5a7 7 0 1 0-14 0 7 7 0 1 0 14 0Zm532-5 7 6-7 6",
];

// Consumer Reels on iPhone, measured in the 589 × 1280 reference viewport.
const reelViewport = { width: 589, height: 1280 };
const reelLabelShapes = [
  [65, 35, 53, 17, 4], [123, 35, 18, 17, 4],
  [417, 35, 29, 19, 4], [458, 35, 27, 18, 5], [496, 34, 43, 20, 5],

  // Counts under Like, Comment, Repost, Share and Save.
  [527, 653, 42, 11, 3], [539, 747, 18, 11, 3], [532, 849, 32, 11, 3],
  [525, 944, 46, 11, 3], [525, 1042, 46, 11, 3],

  // Avatar, username, Follow control and one caption row.
  [21, 1034, 50, 50], [81, 1053, 96, 14, 4], [201, 1053, 55, 13, 4],
  [22, 1103, 279, 13, 4],
];
const reelIcons = [
  // Like, comment, repost, share, save and menu.
  "M548 632c-9-8-16-13-16-19 0-9 11-12 16-4 5-8 16-5 16 4 0 6-7 11-16 19Z",
  "M560 716c3-8-3-18-12-18-8 0-14 6-14 14 0 9 8 16 18 13l9 1-3-6Z",
  "M534 813v-6q0-9 9-9h11m-6-6 6 6-6 6m14 2v7q0 8-9 8h-11m6-6-6 6 6 6",
  "M534 902q-3-5 2-5h23q5 0 3 5l-12 19q-3 4-5-1l-3-11-8-7Zm8 7 14-7",
  "M536 1019v-22q0-4 4-4h16q4 0 4 4v22l-12-10Z",
  "M535 1094h25m-25 11h16",

  // Home, selected video tab, messages, search, and profile.
  "M114 1208l11-10 11 10v13h-7v-9h-8v9h-7Z",
  "M207 1205l8 5-8 5Z",
  "M283 1201h23l-11 21-4-12-8-9Zm8 9 10-5",
  "M384 1215l7 7m-4-13a10 10 0 1 0-20 0 10 10 0 1 0 20 0Z",
  "M457 1217q6-7 12 0m-2-10a4 4 0 1 0-8 0 4 4 0 1 0 8 0Z",
];

function paintBlocks(context, shapes, lineWidth) {
  context.fillStyle = light;
  context.strokeStyle = shadow;
  context.lineWidth = lineWidth;
  for (const [left, top, width, height, radius = Math.min(width, height) / 2] of shapes) {
    context.beginPath();
    context.roundRect(left, top, width, height, radius);
    context.fill();
    context.stroke();
  }
}

function centerPhoneViewport(context, width, height, viewport) {
  const visibleWidth = viewport.width * height / viewport.height;
  const sideCrop = (width - visibleWidth) / 2;
  if (sideCrop > 0) {
    context.fillStyle = "rgba(9, 13, 20, .55)";
    context.fillRect(0, 0, sideCrop, height);
    context.fillRect(width - sideCrop, 0, sideCrop, height);
  }
  context.translate(sideCrop, 0);
}

function paintTikTokGuide(context, width, height) {
  centerPhoneViewport(context, width, height, tiktokViewport);
  const scale = height / tiktokViewport.height;
  context.scale(scale, scale);

  context.fillStyle = "rgba(9, 13, 20, .72)";
  context.beginPath();
  context.roundRect(197, 18, 187, 50, 25);
  context.fill();
  context.fillStyle = "rgba(9, 13, 20, .62)";
  context.fillRect(0, 1121, tiktokViewport.width, tiktokViewport.height - 1121);
  paintBlocks(context, tiktokShapes, 1.8);

  context.lineCap = context.lineJoin = "round";
  const silhouettes = new Path2D(tiktokIcons.join(" "));
  context.strokeStyle = shadow;
  context.lineWidth = 5;
  context.stroke(silhouettes);
  context.strokeStyle = light;
  context.lineWidth = 2.5;
  context.stroke(silhouettes);
}

function paintReelsGuide(context, width, height) {
  centerPhoneViewport(context, width, height, reelViewport);
  const scale = height / reelViewport.height;
  context.scale(scale, scale);
  context.fillStyle = "rgba(9, 13, 20, .72)";
  context.beginPath();
  context.roundRect(196, 20, 188, 48, 24);
  context.fill();
  context.beginPath();
  context.roundRect(72, 1176, 445, 68, 34);
  context.fill();
  context.lineWidth = 1;
  context.strokeStyle = "rgba(242, 246, 252, .26)";
  context.stroke();
  context.beginPath();
  context.roundRect(162, 1183, 96, 55, 27.5);
  context.fillStyle = "rgba(242, 246, 252, .24)";
  context.fill();

  context.fillStyle = "rgba(242, 246, 252, .34)";
  context.fillRect(22, 1147, 545, 2);
  context.fillStyle = light;
  context.fillRect(22, 1147, 48, 2);
  context.beginPath();
  context.arc(308, 1219, 3, 0, 2 * Math.PI);
  context.fill();
  paintBlocks(context, reelLabelShapes, 1.8);

  context.lineCap = context.lineJoin = "round";
  const silhouettes = new Path2D(reelIcons.join(" "));
  silhouettes.roundRect(190, 1043, 78, 31, 9);
  silhouettes.roundRect(200, 1199, 20, 22, 6);
  silhouettes.moveTo(475, 1210);
  silhouettes.arc(463, 1210, 12, 0, 2 * Math.PI);
  context.strokeStyle = shadow;
  context.lineWidth = 5;
  context.stroke(silhouettes);
  context.strokeStyle = light;
  context.lineWidth = 2.5;
  context.stroke(silhouettes);
}

export function paintPlatformGuide(canvas, platform) {
  const { width, height } = canvas;
  const context = canvas.getContext("2d");
  context.clearRect(0, 0, width, height);
  context.save();
  if (platform === "instagram") paintReelsGuide(context, width, height);
  if (platform === "tiktok") paintTikTokGuide(context, width, height);
  context.restore();
}
