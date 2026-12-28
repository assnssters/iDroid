#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Lightweight interactive web viewer for ikernel's panel link (port 27042)."""

import argparse
import base64
import io
import json
import math
import os
import queue
import socket
import struct
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from PIL import Image

try:
    from h11 import ProtocolError
    from wsproto import ConnectionType, WSConnection, events
    from wsproto.utilities import LocalProtocolError, RemoteProtocolError
except ImportError:  # Older hosts running the script outside Docker can still use HTTP.
    WSConnection = None

FRAME, POWER, TOUCH, KEY = 0x42464449, 0x57504449, 0x43544449, 0x594B4449
WHEEL = 0x52434449  # IDCR, kernel/hostlink.h: Digital Crown or vertical scrolling
POINTER = 0x54504449  # IDPT, absolute position and mouse buttons
TOUCH_SLOTS = 5  # kernel/iokit.cpp: g_fingers[5]
SYSTEMS = {"iPad14,1": "iPadOS", "MacBookAir10,1": "macOS", "Watch7,1": "watchOS",
           "AppleTV14,1": "tvOS", "HomeAccessory17,1": "HomeView"}

HTML_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#101114">
<title>iDroid · __SYSTEM__</title>
<style>
  * { box-sizing: border-box; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
  html { background: #101114; color-scheme: dark; }
  body {
    --ratio: 0.462; --top: 42px; --bottom: 88px; --edge: 8px;
    --height: 100vh; --safe-top: env(safe-area-inset-top, 0px); --safe-bottom: env(safe-area-inset-bottom, 0px);
    --room: calc(var(--height) - var(--safe-top) - var(--safe-bottom) - var(--top) - var(--bottom) - 2 * var(--edge));
    --width: calc(var(--room) * var(--ratio));
    margin: 0; color: #f2f3f6; font: 13px system-ui, -apple-system, sans-serif;
    display: flex; flex-direction: column; align-items: center; justify-content: center; height: var(--height);
    padding: calc(var(--safe-top) + var(--edge)) max(var(--edge), env(safe-area-inset-right))
      calc(var(--safe-bottom) + var(--edge)) max(var(--edge), env(safe-area-inset-left));
    overflow: hidden; overscroll-behavior: none;
  }
  @supports (height: 100dvh) { body { --height: 100dvh; } }
  header, footer { flex: none; width: min(100%, clamp(320px, var(--width), 480px)); }
  header, .stats, button { display: flex; align-items: center; }
  header { height: var(--top); justify-content: space-between; padding-bottom: 6px; }
  .stats { gap: 9px; padding-left: 5px; font-size: 12px; font-variant-numeric: tabular-nums; color: #c0c4cc; }
  .stats::before { content: ''; width: 6px; height: 6px; border-radius: 50%; background: #e5b16a; }
  .live .stats::before { background: #5bdeb1; }
  .stats b { font-weight: 600; color: #f5f6fa; }
  .stats span + span { padding-left: 9px; border-left: 1px solid #3a3c42; }
  #stage {
    position: relative; flex: none; width: min(100%, var(--width)); aspect-ratio: var(--ratio);
    background: #000; border-radius: min(28px, 4vh); overflow: hidden;
    box-shadow: 0 12px 42px #0005, 0 0 0 1px #ffffff25;
    touch-action: none; cursor: pointer; -webkit-tap-highlight-color: transparent;
  }
  /* Hit-test the stage, never the JPEG. Mobile browsers offer image actions on hold. */
  #screen {
    display: block; width: 100%; height: 100%; pointer-events: none; -webkit-user-drag: none;
    touch-action: none; -webkit-tap-highlight-color: transparent;
  }
  #screen:not([src]) { visibility: hidden; }
  #status {
    position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
    background: #000c; font-size: 14px; padding: 20px; text-align: center; pointer-events: none;
  }
  footer { height: var(--bottom); padding-top: 10px; }
  .bar { display: none; grid-auto-flow: column; grid-auto-columns: 1fr; gap: 5px; }
  [data-system=iOS] #mobile, [data-system=iPadOS] #mobile, [data-system=HomeView] #homeview,
  [data-system=macOS] #mac, [data-system=watchOS] #watch, [data-system=tvOS] #tv { display: grid; }
  body:not(.expanded):is([data-system=macOS], [data-system=tvOS]) #stage { border-radius: 4px; }
  [data-system=macOS] #stage { cursor: default; }
  .bar span { font-size: 18px; line-height: 18px; }
  #typing { width: 100%; height: 26px; border: 0; font-size: 16px; text-align: center; }
  #typing:not([hidden]) + #meta { display: none; }
  button {
    cursor: pointer; font: inherit; font-size: 11px; padding: 0; color: #e6e8ee; gap: 4px;
    height: 52px; justify-content: center; flex-direction: column; touch-action: manipulation;
    background: #202227; border: 1px solid #303239; border-radius: 12px;
  }
  button svg { width: 18px; height: 18px; fill: none; stroke: currentColor; stroke-width: 1.7;
    stroke-linejoin: round; stroke-linecap: round; pointer-events: none; }
  #fullscreen { flex-direction: row; gap: 7px; height: 34px; padding: 0 7px; font-size: 12px; border: 0; background: none; }
  #fullscreen svg { width: 16px; height: 16px; }
  @media (hover: hover) { button:hover, #fullscreen:hover { background: #2c3037; } }
  button:active, #fullscreen:active { background: #393e48; }
  button:focus-visible { outline: 2px solid #85b9ff; }
  #meta { color: #999eaa; font-size: 11px; text-align: center; line-height: 26px; white-space: nowrap; }
  body.expanded { --top: 34px; --bottom: 0px; --edge: 0px; background: #000; }
  .expanded header { padding: 0 4px; }
  .expanded footer { display: none; }
  .expanded #stage { box-shadow: none; border-radius: 0; }
  body.expanded.side-controls { --top: 0px; }
  .expanded.side-controls header { position: absolute; top: var(--safe-top); left: max(8px, env(safe-area-inset-left));
    height: auto; width: auto; flex-direction: column; align-items: start; gap: 6px; padding-top: 12px; }
</style>
</head>
<body data-system="__SYSTEM__">
  <header>
    <div class="stats">
      <span id="rate" title="Decoded frames per second"><b id="fps">–</b> FPS</span>
      <span title="Round-trip delay to the viewer"><b id="delay">–</b> ms</span>
    </div>
    <button id="fullscreen" aria-pressed="false">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5"/></svg>
      <span>Fullscreen</span>
    </button>
  </header>
  <div id="stage">
    <img id="screen" data-frame="0" alt="__SYSTEM__ screen" draggable="false">
    <div id="status">Waiting for the first __SYSTEM__ frame…</div>
  </div>
  <footer>
    <div class="bar" id="mobile">
      <button onclick="homeSwipe()" title="Home Swipe"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 11l9-8 9 8v9H3zM9 20v-7h6v7"/></svg>Home</button>
      <button onclick="sendKey('power')" title="Wake / Power"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2v9m5-6a9 9 0 1 1-10 0"/></svg>Power</button>
      <button onclick="sendKey('voldown')" title="Volume down"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 9h4l6-5v16l-6-5H3zM17 12h5"/></svg>Vol −</button>
      <button onclick="sendKey('volup')" title="Volume up"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 9h4l6-5v16l-6-5H3zM17 12h5m-2.5-2.5v5"/></svg>Vol +</button>
      <button onclick="controlCenter()" title="Control Center"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="2" y="4" width="20" height="6" rx="3"/><rect x="2" y="14" width="20" height="6" rx="3"/><path d="M6 7h.1M18 17h.1" stroke-width="3"/></svg>Control</button>
    </div>
    <div class="bar" id="tv">
      <button onclick="sendKey('Escape')"><span>‹</span>Back</button>
      <button onclick="sendKey('ArrowLeft')"><span>←</span>Left</button>
      <button onclick="sendKey('ArrowUp')"><span>↑</span>Up</button>
      <button onclick="sendKey('Enter')"><span>●</span>Select</button>
      <button onclick="sendKey('ArrowDown')"><span>↓</span>Down</button>
      <button onclick="sendKey('ArrowRight')"><span>→</span>Right</button>
      <button onclick="sendKey('tvhome')"><span>⌂</span>Home</button>
    </div>
    <div class="bar" id="homeview">
      <button onclick="homeSwipe()"><span>⌂</span>Home</button>
      <button onclick="sendKey('power')"><span>◯</span>Power</button>
      <button onclick="sendKey('voldown')"><span>−</span>Vol −</button>
      <button onclick="sendKey('volup')"><span>+</span>Vol +</button>
    </div>
    <div class="bar" id="watch">
      <button onclick="sendKey('home')" title="Press Digital Crown"><span>◉</span>Crown</button>
      <button onclick="sendKey('power')" title="Press side button"><span>▯</span>Side</button>
      <button onclick="wheel(-24)" title="Turn Digital Crown up"><span>↑</span>Up</button>
      <button onclick="wheel(24)" title="Turn Digital Crown down"><span>↓</span>Down</button>
    </div>
    <div class="bar" id="mac">
      <button id="keyboard" title="Show keyboard"><span>⌨</span>Keyboard</button>
      <button onclick="sendKey('Escape')"><span>⎋</span>Esc</button>
      <button onclick="sendKey('Tab')"><span>⇥</span>Tab</button>
      <button onclick="sendKey('Backspace')"><span>⌫</span>Delete</button>
      <button onclick="sendKey('Enter')"><span>↵</span>Return</button>
    </div>
    <input id="typing" hidden aria-label="Type on macOS" placeholder="Type on macOS · US keyboard"
           autocapitalize="off" autocorrect="off" autocomplete="off" spellcheck="false">
    <div id="meta">Connecting...</div>
  </footer>
<script>
const img = document.getElementById('screen');
const stage = document.getElementById('stage');
const statusEl = document.getElementById('status');
const metaEl = document.getElementById('meta');
const fpsEl = document.getElementById('fps');
const delayEl = document.getElementById('delay');
const full = document.getElementById('fullscreen');
const system = document.body.dataset.system;
let panelReady = img.hasAttribute('src');

const pointers = new Map();
const slots = [0, 1, 2, 3, 4];
let socket;
const sendQueue = [];
let flushing = false;

function coords(e) {
  const r = stage.getBoundingClientRect();
  return [
    Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)),
    Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)),
  ];
}

// The TV takes relative motion on a small remote touchpad. Start each
// gesture in its centre, so a tap near an edge can still swipe in any direction.
function moveTouch(e, p) {
  if (system !== 'tvOS') {
    [p.x, p.y] = coords(e);
    return;
  }
  const dx = e.clientX - p.startX, dy = e.clientY - p.startY;
  if (!p.moved && Math.hypot(dx, dy) < 8) return;
  p.moved = true;
  p.x = Math.min(1, Math.max(0, .5 + dx / 200));
  p.y = Math.min(1, Math.max(0, .5 + dy / 200));
}

async function flushQueue() {
  if (flushing) return;
  flushing = true;
  try {
    while (sendQueue.length > 0) {
      const item = sendQueue.shift();
      try {
        await fetch(item.path, {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(item.body),
          keepalive: item.body.phase >= 2,
        });
      } catch (_) {}
    }
  } finally {
    flushing = false;
  }
}

function controlsReady() {
  return socket === null || (socket && socket.readyState === WebSocket.OPEN);
}

function post(path, body) {
  // A snapshot can be visible before controls are ready. Do not replay a gesture
  // after upgrading: the guest would receive a hold or swipe all at once.
  if (!controlsReady()) return;
  if (socket) {
    // Preserve gesture boundaries even when the uplink is congested.
    if (body.phase === 1 && socket.bufferedAmount > 4096) return;
    socket.send(JSON.stringify({path, body}));
    return;
  }
  // Keep the latest queued move for EACH finger, up to the last gesture boundary.
  if (body.phase === 1) {
    for (let i = sendQueue.length - 1; i >= 0 && sendQueue[i].body.phase === 1; --i) {
      if (sendQueue[i].body.finger === body.finger) {
        sendQueue.splice(i, 1);
        break;
      }
    }
  }
  sendQueue.push({path, body});
  flushQueue();
}

// Keep native selection, the image menu and browser zoom out of guest gestures.
for (const type of ['contextmenu', 'selectstart', 'dragstart', 'gesturestart', 'gesturechange', 'touchstart']) {
  stage.addEventListener(type, e => e.preventDefault(), {passive: false});
}
stage.addEventListener('pointerdown', (e) => {
  e.preventDefault();
  if (!panelReady || !controlsReady() || pointers.has(e.pointerId)) return;
  if (system === 'macOS') {
    if (!e.isPrimary || pointers.size || e.button < 0 || e.button > 2) return;
    stage.focus({preventScroll: true});
    stage.setPointerCapture(e.pointerId);
    const [x, y] = coords(e);
    const p = {x, y, buttons: e.buttons & 7};
    pointers.set(e.pointerId, p);
    post('/api/pointer', {phase: 0, ...p});
    return;
  }
  if (e.button !== 0 || (system === 'tvOS' && pointers.size)) return;
  const held = Array.from(pointers.values(), p => p.finger);
  const finger = slots.find(slot => !held.includes(slot));
  if (finger === undefined) return;
  stage.setPointerCapture(e.pointerId);
  const [x, y] = system === 'tvOS' ? [.5, .5] : coords(e);
  const p = {finger, x, y};
  if (system === 'tvOS') Object.assign(p, {startX: e.clientX, startY: e.clientY});
  pointers.set(e.pointerId, p);
  post('/api/touch', {phase: 0, finger, x, y});
});
stage.addEventListener('pointermove', (e) => {
  const p = pointers.get(e.pointerId);
  if (system === 'macOS') {
    if (!panelReady || (!p && (pointers.size || e.pointerType !== 'mouse' || e.buttons))) return;
    const [x, y] = coords(e);
    if (p) Object.assign(p, {x, y});
    post('/api/pointer', {phase: 1, x, y, buttons: p ? p.buttons : 0});
    return;
  }
  if (!p) return;
  moveTouch(e, p);
  post('/api/touch', {phase: 1, finger: p.finger, x: p.x, y: p.y});
});
function endPointer(e, phase) {
  const p = pointers.get(e.pointerId);
  if (!p) return;
  pointers.delete(e.pointerId);
  // Cancel events may have no coordinates. Keep the last real position.
  if (phase === 2) moveTouch(e, p);
  if (system === 'macOS') post('/api/pointer', {phase, x: p.x, y: p.y, buttons: 0});
  else {
    const select = system === 'tvOS' && phase === 2 && !p.moved;
    post('/api/touch', {phase: select ? 3 : phase, finger: p.finger, x: p.x, y: p.y});
    if (select) sendKey('Enter');
  }
}
stage.addEventListener('pointerup', (e) => endPointer(e, 2));
stage.addEventListener('pointercancel', (e) => endPointer(e, 3));
stage.addEventListener('lostpointercapture', (e) => endPointer(e, 3));
function cancelTouches() {
  for (const pointerId of pointers.keys()) endPointer({pointerId}, 3);
}
window.addEventListener('blur', cancelTouches);
window.addEventListener('pagehide', cancelTouches);
document.addEventListener('visibilitychange', () => { if (document.hidden) cancelTouches(); });

function nativeFull() { return document.fullscreenElement || document.webkitFullscreenElement; }
function expanded(on) {
  cancelTouches();
  document.body.classList.toggle('expanded', on);
  full.setAttribute('aria-pressed', String(on));
  full.querySelector('span').textContent = on ? 'Exit fullscreen' : 'Fullscreen';
  full.querySelector('path').setAttribute('d', on ? 'M4 9h5V4m6 0v5h5M4 15h5v5m6 0v-5h5' : 'M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5');
}
for (const type of ['fullscreenchange', 'webkitfullscreenchange']) {
  document.addEventListener(type, () => expanded(!!nativeFull()));
}
full.addEventListener('click', async () => {
  if (nativeFull()) return (document.exitFullscreen || document.webkitExitFullscreen).call(document);
  if (document.body.classList.contains('expanded')) return expanded(false);
  // Also offer an edge-to-edge layout where the browser disallows native fullscreen.
  expanded(true);
  const root = document.documentElement;
  const request = root.requestFullscreen || root.webkitRequestFullscreen;
  if (request) {
    try { await request.call(root); } catch (_) { /* Keep the in-page layout. */ }
  }
});
window.addEventListener('keydown', e => {
  if (e.key === 'Escape' && document.body.classList.contains('expanded') && !nativeFull()) expanded(false);
});

function sendKey(name) { post('/api/key', {name}); }
function wheel(dy) { post('/api/wheel', {dy}); }
if (system === 'watchOS' || system === 'macOS') {
  stage.addEventListener('wheel', e => {
    if (!panelReady || !e.deltaY || e.ctrlKey) return;
    e.preventDefault();
    const lines = e.deltaMode === 0 ? e.deltaY / 40 : e.deltaY;
    const dy = lines * (system === 'watchOS' ? 8 : -1);
    wheel(Math.max(-120, Math.min(120, dy)));
  }, {passive: false});
}
if (system === 'macOS' || system === 'tvOS') {
  // Limit typing to the focused guest or its explicit soft keyboard field.
  const typing = document.getElementById('typing');
  stage.tabIndex = 0;
  if (system === 'tvOS') stage.addEventListener('pointerdown', () => stage.focus({preventScroll: true}));
  document.getElementById('keyboard').onclick = () => {
    typing.hidden = false;
    typing.focus({preventScroll: true});
  };
  typing.onblur = () => { typing.value = ''; typing.hidden = true; };
  typing.onbeforeinput = e => {
    if (e.inputType === 'deleteContentBackward') {
      e.preventDefault();
      if (panelReady) sendKey('Backspace');
    }
  };
  typing.oninput = e => {
    if (e.isComposing) return;
    const text = typing.value;
    typing.value = '';
    if (panelReady) for (const key of text.slice(0, 64)) if (/^[ -~]$/.test(key)) sendKey(key);
  };
  const special = ['Enter', 'Tab', 'Escape', 'Backspace', 'Delete', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'];
  for (const target of [stage, typing]) target.addEventListener('keydown', e => {
    if (!panelReady || e.isComposing || e.ctrlKey || e.altKey || e.metaKey || (e.shiftKey && e.key === 'Tab')) return;
    if (e.key === 'Escape' && document.body.classList.contains('expanded')) return;
    if (system === 'tvOS' && !['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Enter', 'Escape'].includes(e.key)) return;
    if (!special.includes(e.key) && !(target === stage && /^[ -~]$/.test(e.key))) return;
    e.preventDefault();
    sendKey(e.key);
  });
}
function homeSwipe() { post('/api/swipe', {x0: 0.5, y0: 0.995, x1: 0.5, y1: 0.4, duration: 0.25}); }
function controlCenter() { post('/api/swipe', {x0: 0.85, y0: 0.0, x1: 0.85, y1: 0.45, duration: 0.25}); }

function showStatus(s, transport) {
  panelReady = s.connected && s.frames > 0;
  document.body.classList.toggle('live', panelReady);
  if (panelReady) {
    metaEl.textContent = `${transport} · ${s.width}×${s.height} · frame #${s.frames} · ${s.power ? 'on' : 'off'}`;
  } else {
    pointers.clear();
    statusEl.style.display = 'flex';
    statusEl.textContent = s.connected ? `Waiting for the first ${system} frame…` : `Waiting for the ${system} display service…`;
    metaEl.textContent = `${transport} | ${s.connected ? 'Panel connected' : 'Panel disconnected'}`;
  }
}

// A snapshot in the HTML also covers a static screen: the panel only sends changes.
let aspect = 0;
function fitControls() {
  // Only move the exit button beside a full-height screen if the margin fits it and a safe inset.
  const margin = (window.innerWidth - window.innerHeight * aspect) / 2;
  document.body.classList.toggle('side-controls', aspect > 0 && margin >= 180);
}
window.addEventListener('resize', fitControls);
function visible() {
  const ratio = img.naturalWidth / img.naturalHeight;
  if (ratio && ratio !== aspect) {
    aspect = ratio;
    document.body.style.setProperty('--ratio', ratio);
    fitControls();
  }
  if (panelReady) statusEl.style.display = 'none';
}
if (img.naturalWidth) visible();
img.onload = visible;

// Count decoded WebSocket frames, excluding skipped frames and the HTML preview.
let decoded = 0;
let sampledAt = performance.now();
setInterval(() => {
  const now = performance.now();
  if (socket) fpsEl.textContent = panelReady ? Math.round(decoded * 1000 / (now - sampledAt)) : '–';
  decoded = 0;
  sampledAt = now;
}, 1000);

function connect() {
  const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
  try {
    socket = new WebSocket(`${scheme}//${location.host}/ws?since=${img.dataset.frame}`);
  } catch (_) {
    return useHTTP();
  }
  const ws = socket;
  let opened = false;
  let decoding = false;
  let latest = null;
  let pingAt = null;
  let timer;
  function ping() {
    if (ws.readyState !== WebSocket.OPEN) return;
    if (pingAt !== null) {
      delayEl.textContent = '–';
      return;
    }
    pingAt = performance.now();
    ws.send('ping');
  }
  const timeout = setTimeout(() => ws.close(), 4000);
  ws.onopen = () => {
    clearTimeout(timeout);
    opened = true;
    ping();
    timer = setInterval(ping, 2000);
  };
  function ack() {
    if (ws.readyState === WebSocket.OPEN) ws.send('ack');
  }
  function display(blob) {
    decoding = true;
    const url = URL.createObjectURL(blob);
    img.onload = img.onerror = (event) => {
      URL.revokeObjectURL(url);
      if (socket !== ws) return;
      if (event.type === 'load') {
        ++decoded;
        visible();
      }
      ack();
      decoding = false;
      if (latest) {
        const next = latest;
        latest = null;
        display(next);
      }
    };
    img.src = url;
  }
  ws.onmessage = ({data}) => {
    if (data === 'pong') {
      if (pingAt !== null) delayEl.textContent = Math.round(performance.now() - pingAt);
      pingAt = null;
    } else if (typeof data === 'string') {
      showStatus(JSON.parse(data), 'WebSocket');
    } else if (decoding) {
      if (latest) ack(); // Superseded before decode.
      latest = data;
    } else {
      display(data);
    }
  };
  ws.onclose = () => {
    clearTimeout(timeout);
    clearInterval(timer);
    if (!opened) return useHTTP();
    pointers.clear();
    sendQueue.length = 0;
    panelReady = false;
    document.body.classList.remove('live');
    fpsEl.textContent = delayEl.textContent = '–';
    metaEl.textContent = 'Not connected';
    img.dataset.frame = '0';
    statusEl.style.display = 'flex';
    statusEl.textContent = 'Reconnecting…';
    setTimeout(connect, 300);
  };
}

function useHTTP() {
  socket = null;
  document.getElementById('rate').title = 'Panel frames per second (MJPEG)';
  const stream = '/stream.mjpg?browser';
  img.onload = visible;
  img.onerror = () => setTimeout(() => { img.src = stream; }, 1000);
  img.src = stream;
  pollStatus();
}

let previous;
async function pollStatus() {
  try {
    const start = performance.now();
    const r = await fetch('/api/status', {cache: 'no-store'});
    const s = await r.json();
    const now = performance.now();
    delayEl.textContent = Math.round(now - start);
    // A native MJPEG image has no portable per-frame callback. Sample the panel.
    fpsEl.textContent = previous && s.frames >= previous.frames
      ? Math.round((s.frames - previous.frames) * 1000 / (now - previous.time)) : '–';
    previous = s.frames ? {frames: s.frames, time: now} : null;
    showStatus(s, 'MJPEG');
    if (s.connected && s.frames && img.naturalWidth) visible();
  } catch (e) {
    previous = null;
    panelReady = false;
    document.body.classList.remove('live');
    fpsEl.textContent = delayEl.textContent = '–';
    statusEl.style.display = 'flex';
    statusEl.textContent = 'The viewer does not answer. Reload this page once it runs again.';
    metaEl.textContent = 'Not connected';
  }
  setTimeout(pollStatus, 1000);
}
if (window.WebSocket) connect(); else useHTTP();
</script>
</body>
</html>
"""

KEY_CODES = {
    "power": (0x0C, 0x30),
    "volup": (0x0C, 0xE9),
    "voldown": (0x0C, 0xEA),
    "home": (0x0C, 0x40),
    "tvhome": (0x0C, 0x60),
}

# USB HID Keyboard/Keypad page (0x07), US layout. A key is always sent as a
# complete press, including Shift where required, so no modifier can stay held.
KEYBOARD = {"Enter": 40, "Escape": 41, "Backspace": 42, "Tab": 43, " ": 44, "Delete": 76,
            "ArrowRight": 79, "ArrowLeft": 80, "ArrowDown": 81, "ArrowUp": 82}
KEYBOARD.update({c: i for i, c in enumerate("abcdefghijklmnopqrstuvwxyz1234567890", 4)})
KEYBOARD.update({c: i for i, c in enumerate("-=[]\\", 45)})
KEYBOARD.update({c: i for i, c in enumerate(";'`,./", 51)})
SHIFTED = dict(zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ!@#$%^&*()_+{}|:"~<>?',
                   "abcdefghijklmnopqrstuvwxyz1234567890-=[]\\;'`,./", strict=True))


def recv_exact(sock: socket.socket, n: int) -> bytearray:
    buf = bytearray(n)
    view = memoryview(buf)
    while view:
        count = sock.recv_into(view)
        if not count:
            raise EOFError("panel link closed")
        view = view[count:]
    return buf


def encode_frame(rgba, width, height, max_width):
    # The panel is opaque. Ignore alpha and share the receive buffer until resize.
    image = Image.frombuffer("RGBX", (width, height), rgba, "raw", "RGBX", 0, 1)
    if width > max_width:
        size = (max_width, max(1, height * max_width // width))
        image = image.resize(size, Image.Resampling.BILINEAR)
    out = io.BytesIO()
    image.convert("RGB").save(out, format="JPEG", quality=82)
    return out.getvalue()


class PanelBridge:
    def __init__(self, host: str, port: int, max_width: int = 720):
        self.host = host
        self.port = port
        self.max_width = max_width
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.sock: socket.socket | None = None
        self.send_lock = threading.Lock()
        self.input_lock = threading.Lock()
        self.contacts = {}  # panel slot -> (WebSocket owner or None for HTTP, x, y)
        self.mouse = None  # (owner, x, y) while a button is held
        self.connected = False
        self.power = True
        self.width = 0
        self.height = 0
        self.frames = 0
        self.jpeg: bytes | None = None

    def status(self) -> dict:
        """Snapshot under self.lock; never advertise a previous connection's frame."""
        return dict(connected=self.connected, power=self.power, width=self.width,
                    height=self.height, frames=self.frames if self.jpeg else 0)

    def start(self) -> None:
        t = threading.Thread(target=self._loop, daemon=True)
        t.start()

    def _loop(self) -> None:
        while True:
            s = None
            try:
                s = socket.create_connection((self.host, self.port), timeout=5.0)
                s.settimeout(None)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                with self.cond:
                    self.sock = s
                    self.connected = True
                    self.cond.notify_all()
                while True:
                    magic, a, b, c = struct.unpack("<4I", recv_exact(s, 16))
                    if magic == FRAME:
                        if not a or not b or a * b * 4 > 64 << 20:
                            raise ValueError(f"invalid panel frame dimensions: {a}x{b}")
                        rgba = recv_exact(s, a * b * 4)
                        jpg = encode_frame(rgba, a, b, self.max_width)
                        with self.cond:
                            self.width = a
                            self.height = b
                            self.frames += 1
                            self.jpeg = jpg
                            self.cond.notify_all()
                    elif magic == POWER:
                        with self.cond:
                            self.power = bool(a)
                            self.cond.notify_all()
            except Exception:
                with self.cond:
                    self.connected = False
                    self.sock = None
                    self.jpeg = None
                    self.width = self.height = 0
                    self.cond.notify_all()
                with self.input_lock:
                    self.contacts.clear()
                    self.mouse = None
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass
                time.sleep(1.0)

    def send_raw(self, data: bytes) -> bool:
        with self.lock:
            s = self.sock
        if s is None:
            return False
        try:
            with self.send_lock:
                s.sendall(data)
            return True
        except Exception:
            return False

    def _send_touch(self, phase: int, x: float, y: float, finger: int = 1) -> bool:
        return self.send_raw(struct.pack("<IIIff", TOUCH, finger, phase, float(x), float(y)))

    def touch(self, phase: int, x: float, y: float, finger: int = 1, owner=None) -> bool:
        with self.input_lock:
            contact = self.contacts.get(finger)
            if phase == 0:
                if contact and contact[0] is not None:
                    return False  # A WebSocket viewer is holding this slot.
                # An HTTP client can disappear without sending an up or cancel.
                if contact:
                    self._send_touch(3, contact[1], contact[2], finger)
            elif not contact or contact[0] is not owner:
                return False
            sent = self._send_touch(phase, x, y, finger)
            if sent and phase < 2:
                self.contacts[finger] = (owner, x, y)
            else:
                self.contacts.pop(finger, None)
            return sent

    def cancel_touches(self, owner):
        with self.input_lock:
            for finger, (source, x, y) in list(self.contacts.items()):
                if source is owner:
                    self._send_touch(3, x, y, finger)
                    del self.contacts[finger]
            if self.mouse and self.mouse[0] is owner:
                self._send_pointer(0, *self.mouse[1:])
                self.mouse = None

    def _send_pointer(self, buttons: int, x: float, y: float) -> bool:
        return self.send_raw(struct.pack('<IIIff', POINTER, buttons, 1, x, y))

    def pointer(self, buttons: int, x: float, y: float, owner=None) -> bool:
        with self.input_lock:
            if self.mouse and self.mouse[0] is not None and self.mouse[0] is not owner:
                return False
            sent = self._send_pointer(buttons, x, y)
            self.mouse = (owner, x, y) if sent and buttons else None
            return sent

    def key(self, name: str) -> bool:
        if name in KEY_CODES:
            page, usage = KEY_CODES[name]
        elif name in KEYBOARD or name in SHIFTED:
            page, usage = 7, KEYBOARD[SHIFTED.get(name, name)]
        else:
            return False
        keys = [0xE1, usage] if name in SHIFTED else [usage]
        with self.input_lock:
            if not self.send_raw(b''.join(struct.pack('<5I', KEY, page, code, 1, 0) for code in keys)):
                return False
            time.sleep(0.02 if page == 7 else 0.06)
            return self.send_raw(b''.join(struct.pack('<5I', KEY, page, code, 0, 0) for code in reversed(keys)))

    def wheel(self, dy: float) -> bool:
        with self.input_lock:
            return self.send_raw(struct.pack('<If3I', WHEEL, dy, 0, 0, 0))

    def swipe(self, x0: float, y0: float, x1: float, y1: float, duration: float = 0.25) -> None:
        duration = max(0.02, min(float(duration), 5.0))
        steps = max(2, int(duration * 60))
        with self.input_lock:
            finger = next((i for i in range(TOUCH_SLOTS) if i not in self.contacts), None)
            if finger is None or not self._send_touch(0, x0, y0, finger):
                return
            for i in range(1, steps + 1):
                t = i / steps
                time.sleep(duration / steps)
                self._send_touch(1, x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, finger)
            self._send_touch(2, x1, y1, finger)


MAX_CONTROL_BODY = 1 << 20


class InvalidContentLength(ValueError):
    pass


class ContentTooLarge(ValueError):
    pass


class InvalidControl(ValueError):
    """A control request whose body names something the panel cannot use."""


def control_number(data: dict, key: str, default, low: float, high: float):
    """The number `key` of a control body, or InvalidControl saying what is wrong with it."""
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidControl(f"{key} is not a number")
    if not low <= value <= high or not math.isfinite(value):
        raise InvalidControl(f"{key} is outside {low:g}..{high:g}")
    return value


def parse_content_length(value: str | None) -> int:
    """Length of a JSON control request; reject missing, invalid, negative or huge values."""
    if value is None:
        raise InvalidContentLength("missing Content-Length")
    value = value.strip()
    if not value or not value.isascii() or not value.isdigit():
        raise InvalidContentLength("invalid Content-Length")
    # Bound the digits before int(): Python 3.11+ refuses very long digit strings itself
    # (ValueError, not our error type), and leading zeros count toward that limit. A body
    # over MAX_CONTROL_BODY is rejected whatever the remaining digits are.
    digits = value.lstrip("0") or "0"
    if len(digits) > len(str(MAX_CONTROL_BODY)):
        raise ContentTooLarge("control request body too large")
    length = int(digits)
    if length > MAX_CONTROL_BODY:
        raise ContentTooLarge("control request body too large")
    return length


def _host_matches(url_header: str, host_header: str) -> bool:
    try:
        parsed = urlparse(url_header)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    return parsed.netloc.lower() == host_header.strip().lower()


def _reject_constant(name: str):
    raise InvalidControl(f"{name} is not a number the panel can use")


def decode_control(text: str) -> dict:
    try:
        data = json.loads(text, parse_constant=_reject_constant)
    except InvalidControl:
        raise
    except (ValueError, RecursionError) as e:
        raise InvalidControl("control body is not JSON") from e
    if not isinstance(data, dict):
        raise InvalidControl("control body is not a JSON object")
    return data


def dispatch_control(bridge, path, data, owner=None):
    """Both transports use the same validation and serialized panel writes."""
    if not isinstance(data, dict):
        raise InvalidControl("control body is not a JSON object")
    if path == "/api/touch":
        finger = control_number(data, "finger", 1, 0, TOUCH_SLOTS - 1)
        if finger != int(finger):
            raise InvalidControl("finger must be an integer")
        phase = control_number(data, "phase", 0, 0, 3)
        if phase != int(phase):
            raise InvalidControl("touch phase must be an integer")
        x = control_number(data, "x", 0.5, 0.0, 1.0)
        y = control_number(data, "y", 0.5, 0.0, 1.0)
        bridge.touch(int(phase), x, y, int(finger), owner)
    elif path == "/api/pointer":
        buttons = control_number(data, "buttons", 0, 0, 7)
        if not isinstance(buttons, int):
            raise InvalidControl("buttons must be an integer")
        bridge.pointer(buttons, control_number(data, "x", 0.5, 0, 1), control_number(data, "y", 0.5, 0, 1), owner)
    elif path == "/api/key":
        name = data.get("name", "")
        if not isinstance(name, str) or (name not in KEY_CODES and name not in KEYBOARD and name not in SHIFTED):
            raise InvalidControl(f"unknown key: {name!r}")
        bridge.key(name)
    elif path == "/api/wheel":
        bridge.wheel(control_number(data, "dy", 0, -120, 120))
    elif path == "/api/swipe":
        bridge.swipe(
            control_number(data, "x0", 0.5, 0.0, 1.0),
            control_number(data, "y0", 0.99, 0.0, 1.0),
            control_number(data, "x1", 0.5, 0.0, 1.0),
            control_number(data, "y1", 0.4, 0.0, 1.0),
            control_number(data, "duration", 0.25, 0.0, 60.0),
        )
    else:
        raise KeyError(path)


class WebViewer:
    # One outstanding JPEG would cap a 200 ms link at five frames per second.
    # Bound each browser independently and skip to the latest frame on each ack.
    WINDOW = 3
    MAX_PENDING_CONTROLS = 128

    def __init__(self, bridge, ws, connection):
        self.bridge = bridge
        self.ws = ws
        self.connection = connection
        self.protocol_lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.in_flight = 0
        self.closed = threading.Event()
        self.controls = queue.Queue(maxsize=self.MAX_PENDING_CONTROLS)

    def send(self, event):
        # Never hold the panel or parser lock while waiting on a slow download.
        with self.write_lock:
            with self.protocol_lock:
                data = self.ws.send(event)
            self.connection.sendall(data)

    def shutdown(self):
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def stream(self, last):
        bridge = self.bridge
        state = None

        def changed():
            return (self.closed.is_set() or state != (bridge.connected, bridge.power, bridge.jpeg is not None)
                    or (bridge.jpeg and last != bridge.frames and self.in_flight < self.WINDOW))

        try:
            while True:
                with bridge.cond:
                    ready = bridge.cond.wait_for(changed, timeout=15)
                    if self.closed.is_set():
                        return
                    state = (bridge.connected, bridge.power, bridge.jpeg is not None)
                    status = bridge.status()
                    jpg = None
                    if bridge.jpeg and last != bridge.frames and self.in_flight < self.WINDOW:
                        last = bridge.frames
                        jpg = bridge.jpeg
                        self.in_flight += 1
                if not ready:
                    self.send(events.Ping())
                    continue
                self.send(events.TextMessage(data=json.dumps(status)))
                if jpg:
                    self.send(events.BytesMessage(data=jpg))
        except (OSError, LocalProtocolError):
            self.shutdown()

    def run_controls(self):
        # Swipes and keys can take several frame intervals. Keep their order
        # without holding up the reader that receives frame acknowledgements.
        try:
            while True:
                item = self.controls.get()
                if self.closed.is_set():
                    return
                dispatch_control(self.bridge, item.get("path"), item.get("body"), self)
        except (InvalidControl, KeyError):
            try:
                self.send(events.CloseConnection(code=1008, reason="Invalid control"))
            except (OSError, LocalProtocolError):
                pass
            self.shutdown()
        finally:
            self.bridge.cancel_touches(self)

    def receive(self, reader):
        message = ""
        while data := reader.read1(8192):
            with self.protocol_lock:
                self.ws.receive_data(data)
                incoming = list(self.ws.events())
            for event in incoming:
                if isinstance(event, events.CloseConnection):
                    self.send(event.response())
                    return
                if isinstance(event, events.Ping):
                    self.send(event.response())
                elif isinstance(event, events.BytesMessage):
                    self.send(events.CloseConnection(code=1003))
                    return
                elif isinstance(event, events.TextMessage):
                    message += event.data
                    if len(message) > 4096:
                        self.send(events.CloseConnection(code=1009))
                        return
                    if not event.message_finished:
                        continue
                    if message == "ack":
                        with self.bridge.cond:
                            if self.in_flight:
                                self.in_flight -= 1
                                self.bridge.cond.notify_all()
                    elif message == "ping":
                        # Browser JS cannot time WebSocket protocol ping frames.
                        self.send(events.TextMessage(data="pong"))
                    else:
                        item = decode_control(message)
                        try:
                            self.controls.put_nowait(item)
                        except queue.Full:
                            self.send(events.CloseConnection(code=1013, reason="Too many pending controls"))
                            return
                    message = ""

    def run(self, reader, since):
        self.connection.settimeout(45)
        writer = threading.Thread(target=self.stream, args=(since,), daemon=True)
        worker = threading.Thread(target=self.run_controls, daemon=True)
        writer.start()
        worker.start()
        try:
            try:
                self.receive(reader)
            except InvalidControl:
                self.send(events.CloseConnection(code=1008, reason="Invalid control"))
        except (OSError, LocalProtocolError, RemoteProtocolError):
            pass  # The browser closed the page or the tunnel dropped.
        finally:
            with self.bridge.cond:
                self.closed.set()
                self.bridge.cond.notify_all()
            # Wake an idle worker. A full queue already has an item to wake it;
            # in either case the worker drops pending input and cancels its contacts.
            try:
                self.controls.put_nowait(None)
            except queue.Full:
                pass


def make_handler(bridge: PanelBridge):
    system = SYSTEMS.get(os.environ.get('IDROID_DEVICE'), 'iOS')
    viewer = HTML_PAGE.replace('__SYSTEM__', system)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def log_message(self, fmt, *args):
            pass

        def _same_origin_ok(self, websocket=False) -> bool:
            host = self.headers.get("Host", "").strip()
            if not host:
                return False
            sec_fetch_site = self.headers.get("Sec-Fetch-Site")
            if sec_fetch_site is not None and sec_fetch_site.strip().lower() != "same-origin":
                return False
            origin = self.headers.get("Origin")
            if websocket:
                return bool(origin and _host_matches(origin, host))
            if origin is not None:
                if origin.strip().lower() == "null" or not _host_matches(origin, host):
                    return False
            else:
                referer = self.headers.get("Referer")
                if referer is not None and not _host_matches(referer, host):
                    return False
            ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                return False
            return True

        def _websocket(self):
            self.close_connection = True
            if WSConnection is None:
                self.send_error(HTTPStatus.NOT_IMPLEMENTED)
                return
            if not self._same_origin_ok(websocket=True):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            ws = WSConnection(ConnectionType.SERVER)
            try:
                headers = [(k.encode("ascii"), v.encode("latin1")) for k, v in self.headers.items()]
                ws.initiate_upgrade_connection(headers, self.path)
                since = int(parse_qs(urlparse(self.path).query).get("since", ["0"])[0])
                response = ws.send(events.AcceptConnection())
            except (LocalProtocolError, RemoteProtocolError, ProtocolError, ValueError):
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            self.wfile.write(response)
            WebViewer(bridge, ws, self.connection).run(self.rfile, since)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                with bridge.lock:
                    jpg, frame = bridge.jpeg, bridge.frames
                page = viewer
                if jpg:
                    preview = base64.b64encode(jpg).decode("ascii")
                    page = page.replace('data-frame="0"',
                                        f'data-frame="{frame}" src="data:image/jpeg;base64,{preview}"')
                body = page.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path.partition("?")[0] == "/ws":
                self._websocket()
            elif self.path == "/api/status":
                with bridge.lock:
                    payload = json.dumps(bridge.status()).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            elif self.path == "/frame.jpg":
                with bridge.lock:
                    jpg = bridge.jpeg
                if not jpg:
                    self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "no frame yet")
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpg)))
                self.end_headers()
                self.wfile.write(jpg)
            elif self.path in ("/stream.mjpg", "/stream.mjpg?browser"):
                self.close_connection = True
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                last_seq = -1
                try:
                    # Chrome waits for the next part's complete headers before painting.
                    # Send them with the current JPEG, even if the screen stays still.
                    # Keep per-part lengths on the original endpoint for non-browser clients.
                    browser = self.path.endswith("?browser")
                    boundary = b"--frame\r\nContent-Type: image/jpeg\r\n"
                    if browser:
                        boundary += b"\r\n"
                    self.wfile.write(boundary)
                    while True:
                        with bridge.cond:
                            while bridge.frames == last_seq or bridge.jpeg is None:
                                bridge.cond.wait(timeout=2.0)
                            jpg = bridge.jpeg
                            last_seq = bridge.frames
                        length = b"" if browser else f"Content-Length: {len(jpg)}\r\n\r\n".encode()
                        self.wfile.write(length + jpg + b"\r\n" + boundary)
                        self.wfile.flush()
                except Exception:
                    pass
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self):
            if not self._same_origin_ok():
                self.send_error(HTTPStatus.FORBIDDEN, "cross-origin or non-JSON control request rejected")
                return
            try:
                n = parse_content_length(self.headers.get("Content-Length"))
            except ContentTooLarge as e:
                self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, str(e))
                return
            except InvalidContentLength as e:
                self.send_error(HTTPStatus.BAD_REQUEST, str(e))
                return
            raw = self.rfile.read(n) if n > 0 else b""
            try:
                dispatch_control(bridge, self.path, decode_control(raw.decode("utf-8")))
            except (UnicodeDecodeError, InvalidControl) as e:
                self.send_error(HTTPStatus.BAD_REQUEST, str(e))
                return
            except KeyError:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.end_headers()

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel-host", default="127.0.0.1")
    ap.add_argument("--panel-port", type=int, default=27042)
    ap.add_argument("--listen-host", default="0.0.0.0")
    ap.add_argument("--listen-port", type=int, default=8080)
    ap.add_argument("--max-width", type=int, default=os.environ.get("IDROID_WEB_WIDTH", "720"))
    args = ap.parse_args()
    if args.max_width <= 0:
        ap.error("--max-width must be positive")

    bridge = PanelBridge(args.panel_host, args.panel_port, args.max_width)
    bridge.start()
    srv = ThreadingHTTPServer((args.listen_host, args.listen_port), make_handler(bridge))
    print(f"[web-panel] listening on http://{args.listen_host}:{args.listen_port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
