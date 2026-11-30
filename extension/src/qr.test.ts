import assert from "node:assert/strict";
import { visibleWidth } from "@earendil-works/pi-tui";
import jsqrModule from "jsqr";
import { test } from "vitest";
import { qrLines, qrMatrix } from "./qr.ts";

type Reader = (
  data: Uint8ClampedArray,
  width: number,
  height: number,
) => { data: string } | null;
// jsqr is CommonJS: its function is the module itself or its default, by loader.
const jsQR: Reader = ((m: unknown) =>
  typeof m === "function" ? m : (m as { default: Reader }).default)(
  jsqrModule,
) as Reader;

/** Draw the matrix as an image and decode it with jsQR: an independent reader. */
function decode(text: string): string | undefined {
  const m = qrMatrix(text);
  const scale = 4;
  const quiet = 4;
  const size = (m.length + quiet * 2) * scale;
  const pixels = new Uint8ClampedArray(size * size * 4).fill(255);
  for (let y = 0; y < m.length; y++) {
    for (let x = 0; x < m.length; x++) {
      if (!m[y][x]) continue;
      for (let dy = 0; dy < scale; dy++) {
        for (let dx = 0; dx < scale; dx++) {
          const px = (x + quiet) * scale + dx;
          const py = (y + quiet) * scale + dy;
          const i = (py * size + px) * 4;
          pixels[i] = pixels[i + 1] = pixels[i + 2] = 0;
        }
      }
    }
  }
  return jsQR(pixels, size, size)?.data;
}

test("what it encodes, a reader decodes, at every version it makes", () => {
  // Made up: the shape and length of a real invite link, for the QR sizes.
  const link =
    "https://connect.relay.example.org/i/EXAMPLE0invite0id00000#v=0&s=EXAMPLE0not0a0real0secret000000000000000000";
  const sizes = new Set<number>();
  for (const text of [
    "x",
    "hello",
    link,
    link.repeat(2),
    "é ünïcode ✓",
    "a".repeat(260),
  ]) {
    assert.equal(decode(text), text, `decoding ${text.length} bytes`);
    sizes.add(qrMatrix(text).length);
  }
  for (let n = 1; n <= 271; n += 9) {
    const text = "z".repeat(n);
    assert.equal(decode(text), text, `decoding ${n} bytes`);
  }
  assert.ok(sizes.size >= 4);
});

test("a link too long for the versions it makes is refused", () => {
  assert.throws(() => qrMatrix("a".repeat(400)), /too long/);
});

test("drawn two modules a line, in fixed colours, with a quiet zone", () => {
  const lines = qrLines("hello");
  const width = qrMatrix("hello").length + 4;
  assert.equal(lines.length, Math.ceil(width / 2));
  for (const l of lines) {
    assert.equal(visibleWidth(l), width);
    assert.ok(l.endsWith("\x1b[0m"));
  }
  assert.match(lines[0], /38;5;231;48;5;231m▀/); // the quiet zone is white
});
