#!/usr/bin/env node
/*
 * Test fixture plugin. Behaves like a real Stream Deck plugin: connects to the
 * host WebSocket, registers, then answers key events. It carries its own tiny
 * WebSocket client so the fixture needs no npm install (Node 18 has no global
 * WebSocket), which also exercises masked client frames against our server.
 */
'use strict';
const net = require('net');
const crypto = require('crypto');

const args = process.argv.slice(2);
const arg = (name, dflt) => {
  const i = args.indexOf(name);
  return i >= 0 && i + 1 < args.length ? args[i + 1] : dflt;
};

const port = Number(arg('-port', 0));
const pluginUUID = arg('-pluginUUID', '');
const info = JSON.parse(arg('-info', '{}'));

if (!port || !pluginUUID) {
  console.error('missing -port/-pluginUUID');
  process.exit(1);
}

const GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';
const key = crypto.randomBytes(16).toString('base64');
const sock = net.connect(port, '127.0.0.1');
let upgraded = false;
let buf = Buffer.alloc(0);

function frame(payload) {
  const data = Buffer.from(JSON.stringify(payload), 'utf8');
  const mask = crypto.randomBytes(4);
  const masked = Buffer.alloc(data.length);
  for (let i = 0; i < data.length; i++) masked[i] = data[i] ^ mask[i & 3];
  let header;
  if (data.length < 126) {
    header = Buffer.from([0x81, 0x80 | data.length]);
  } else if (data.length < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x81; header[1] = 0x80 | 126;
    header.writeUInt16BE(data.length, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x81; header[1] = 0x80 | 127;
    header.writeUInt32BE(0, 2);
    header.writeUInt32BE(data.length, 6);
  }
  return Buffer.concat([header, mask, masked]);
}

function send(payload) {
  if (!upgraded) return;
  sock.write(frame(payload));
}

let count = 0;

function handle(payload) {
  if (payload.event === 'registerPlugin') return;
  if (payload.event === 'willAppear') {
    send({ event: 'setTitle', context: payload.context, payload: { title: 'Appeared', target: 0 } });
    return;
  }
  if (payload.event === 'keyDown') {
    count += 1;
    send({ event: 'setTitle', context: payload.context, payload: { title: String(count), target: 0 } });
    send({
      event: 'setImage', context: payload.context,
      payload: { image: 'data:image/svg+xml;base64,' + Buffer.from('<svg xmlns="http://www.w3.org/2000/svg" width="72" height="72"><rect width="72" height="72" fill="#2b6"/></svg>').toString('base64'), target: 0 },
    });
    send({ event: 'setState', context: payload.context, payload: { state: count % 2 } });
    send({ event: 'logMessage', payload: { message: 'pressed ' + count } });
    send({ event: 'sendToPropertyInspector', action: payload.action, context: payload.context, payload: { count } });
    return;
  }
  if (payload.event === 'dialRotate' || payload.event === 'dialPress') {
    send({ event: 'setTitle', context: payload.context, payload: { title: 'dial' } });
  }
}

function onFrames() {
  while (buf.length >= 2) {
    const fin = (buf[0] & 0x80) !== 0;
    const opcode = buf[0] & 0x0f;
    const masked = (buf[1] & 0x80) !== 0;
    let len = buf[1] & 0x7f;
    let off = 2;
    if (len === 126) { if (buf.length < 4) return; len = buf.readUInt16BE(2); off = 4; }
    else if (len === 127) { if (buf.length < 10) return; len = Number(buf.readBigUInt64BE(2)); off = 10; }
    const maskLen = masked ? 4 : 0;
    if (buf.length < off + maskLen + len) return;
    let payload = buf.slice(off + maskLen, off + maskLen + len);
    if (masked) {
      const m = buf.slice(off, off + 4);
      const out = Buffer.alloc(len);
      for (let i = 0; i < len; i++) out[i] = payload[i] ^ m[i & 3];
      payload = out;
    }
    buf = buf.slice(off + maskLen + len);
    if (opcode === 0x1) {
      try { handle(JSON.parse(payload.toString('utf8'))); } catch (e) { /* ignore */ }
    } else if (opcode === 0x8) {
      process.exit(0);
    } else if (opcode === 0x9) {
      const pong = Buffer.alloc(2 + payload.length);
      pong[0] = 0x8a; pong[1] = 0x80 | payload.length;
      sock.write(Buffer.concat([pong.slice(0, 2), crypto.randomBytes(4), payload]));
    }
  }
}

sock.on('connect', () => {
  sock.write(
    'GET / HTTP/1.1\r\n' +
    'Host: 127.0.0.1:' + port + '\r\n' +
    'Upgrade: websocket\r\nConnection: Upgrade\r\n' +
    'Sec-WebSocket-Key: ' + key + '\r\nSec-WebSocket-Version: 13\r\n\r\n'
  );
});

sock.on('data', (chunk) => {
  buf = Buffer.concat([buf, chunk]);
  if (!upgraded) {
    const idx = buf.indexOf('\r\n\r\n');
    if (idx < 0) return;
    const head = buf.slice(0, idx).toString('latin1');
    buf = buf.slice(idx + 4);
    if (!/101/.test(head.split('\r\n')[0])) {
      console.error('handshake failed: ' + head.split('\r\n')[0]);
      process.exit(1);
    }
    const expected = crypto.createHash('sha1').update(key + GUID).digest('base64');
    if (!head.includes(expected)) {
      console.error('bad accept key');
      process.exit(1);
    }
    upgraded = true;
    send({ event: 'registerPlugin', uuid: pluginUUID });
  }
  onFrames();
});

sock.on('error', (e) => { console.error('socket error: ' + e.message); process.exit(1); });
sock.on('close', () => process.exit(0));
process.on('SIGTERM', () => process.exit(0));
console.error('demo plugin ready, plugin UUID ' + pluginUUID + ' info.plugin=' + (info.plugin && info.plugin.uuid));
