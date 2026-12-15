import { useMemo } from 'react';

interface QrVersionSpec {
  version: number;
  ecPerBlock: number;
  g1Blocks: number;
  g1Data: number;
  g2Blocks: number;
  align: readonly number[];
}

// ISO/IEC 18004 Table 9 (Error Correction Level M) for Versions 1–10 (up to 213 UTF-8 bytes).
const QR_VERSIONS_M: readonly QrVersionSpec[] = [
  { version: 1, ecPerBlock: 10, g1Blocks: 1, g1Data: 16, g2Blocks: 0, align: [] },
  { version: 2, ecPerBlock: 16, g1Blocks: 1, g1Data: 28, g2Blocks: 0, align: [6, 18] },
  { version: 3, ecPerBlock: 26, g1Blocks: 1, g1Data: 44, g2Blocks: 0, align: [6, 22] },
  { version: 4, ecPerBlock: 18, g1Blocks: 2, g1Data: 32, g2Blocks: 0, align: [6, 26] },
  { version: 5, ecPerBlock: 24, g1Blocks: 2, g1Data: 43, g2Blocks: 0, align: [6, 30] },
  { version: 6, ecPerBlock: 16, g1Blocks: 4, g1Data: 27, g2Blocks: 0, align: [6, 34] },
  { version: 7, ecPerBlock: 18, g1Blocks: 4, g1Data: 31, g2Blocks: 0, align: [6, 22, 38] },
  { version: 8, ecPerBlock: 22, g1Blocks: 2, g1Data: 38, g2Blocks: 2, align: [6, 24, 42] },
  { version: 9, ecPerBlock: 22, g1Blocks: 3, g1Data: 36, g2Blocks: 2, align: [6, 26, 46] },
  { version: 10, ecPerBlock: 26, g1Blocks: 4, g1Data: 43, g2Blocks: 1, align: [6, 28, 50] },
];

// GF(256) exp/log lookup tables using primitive polynomial 0x11d.
const GF_EXP = new Uint8Array(512);
const GF_LOG = new Uint8Array(256);
(() => {
  let x = 1;
  for (let i = 0; i < 255; i += 1) {
    GF_EXP[i] = x;
    GF_LOG[x] = i;
    x <<= 1;
    if (x & 0x100) x ^= 0x11d;
  }
  for (let i = 255; i < 512; i += 1) {
    GF_EXP[i] = GF_EXP[i - 255];
  }
})();

function gfMul(a: number, b: number): number {
  if (a === 0 || b === 0) return 0;
  return GF_EXP[GF_LOG[a] + GF_LOG[b]];
}

function rsGeneratorPoly(degree: number): Uint8Array {
  let poly = new Uint8Array([1]);
  for (let i = 0; i < degree; i += 1) {
    const next = new Uint8Array(poly.length + 1);
    const root = GF_EXP[i];
    for (let j = 0; j < poly.length; j += 1) {
      next[j] ^= poly[j];
      next[j + 1] ^= gfMul(poly[j], root);
    }
    poly = next;
  }
  return poly;
}

function rsRemainder(data: Uint8Array, ecCount: number, gen: Uint8Array): Uint8Array {
  const rem = new Uint8Array(ecCount);
  for (let i = 0; i < data.length; i += 1) {
    const factor = data[i] ^ rem[0];
    for (let j = 0; j < ecCount - 1; j += 1) {
      rem[j] = rem[j + 1];
    }
    rem[ecCount - 1] = 0;
    if (factor !== 0) {
      for (let j = 0; j < ecCount; j += 1) {
        rem[j] ^= gfMul(gen[j + 1], factor);
      }
    }
  }
  return rem;
}

function totalDataCodewords(spec: QrVersionSpec): number {
  return spec.g1Blocks * spec.g1Data + spec.g2Blocks * (spec.g1Data + 1);
}

function selectSpec(byteLength: number): QrVersionSpec {
  for (const spec of QR_VERSIONS_M) {
    const countBits = spec.version <= 9 ? 8 : 16;
    const capacityBits = totalDataCodewords(spec) * 8;
    if (4 + countBits + byteLength * 8 <= capacityBits) {
      return spec;
    }
  }
  throw new RangeError(`QR payload exceeds Version 10-M capacity (${byteLength} bytes).`);
}

function encodeDataCodewords(bytes: Uint8Array, spec: QrVersionSpec): Uint8Array {
  const totalBytes = totalDataCodewords(spec);
  const totalBits = totalBytes * 8;
  const bits: number[] = [];

  const pushBits = (val: number, len: number) => {
    for (let i = len - 1; i >= 0; i -= 1) {
      bits.push((val >>> i) & 1);
    }
  };

  // Byte mode indicator (0100) + length indicator + UTF-8 payload.
  pushBits(0b0100, 4);
  pushBits(bytes.length, spec.version <= 9 ? 8 : 16);
  for (let i = 0; i < bytes.length; i += 1) {
    pushBits(bytes[i], 8);
  }

  // Up to 4 terminator zero bits, then pad to byte boundary.
  const termLen = Math.min(4, totalBits - bits.length);
  for (let i = 0; i < termLen; i += 1) bits.push(0);
  while (bits.length % 8 !== 0) bits.push(0);

  const out = new Uint8Array(totalBytes);
  const filledBytes = bits.length / 8;
  for (let i = 0; i < filledBytes; i += 1) {
    let b = 0;
    for (let j = 0; j < 8; j += 1) {
      b = (b << 1) | bits[i * 8 + j];
    }
    out[i] = b;
  }

  // ISO/IEC 18004 pad codewords: 0xEC, 0x11 alternating.
  for (let i = filledBytes; i < totalBytes; i += 1) {
    out[i] = (i - filledBytes) % 2 === 0 ? 0xec : 0x11;
  }
  return out;
}

function interleaveCodewords(data: Uint8Array, spec: QrVersionSpec): Uint8Array {
  const gen = rsGeneratorPoly(spec.ecPerBlock);
  const dataBlocks: Uint8Array[] = [];
  const ecBlocks: Uint8Array[] = [];

  let offset = 0;
  for (let i = 0; i < spec.g1Blocks; i += 1) {
    const block = data.subarray(offset, offset + spec.g1Data);
    offset += spec.g1Data;
    dataBlocks.push(block);
    ecBlocks.push(rsRemainder(block, spec.ecPerBlock, gen));
  }
  for (let i = 0; i < spec.g2Blocks; i += 1) {
    const block = data.subarray(offset, offset + spec.g1Data + 1);
    offset += spec.g1Data + 1;
    dataBlocks.push(block);
    ecBlocks.push(rsRemainder(block, spec.ecPerBlock, gen));
  }

  const totalBlocks = dataBlocks.length;
  const maxDataLen = spec.g2Blocks > 0 ? spec.g1Data + 1 : spec.g1Data;
  const result = new Uint8Array(data.length + totalBlocks * spec.ecPerBlock);

  let pos = 0;
  for (let i = 0; i < maxDataLen; i += 1) {
    for (let b = 0; b < totalBlocks; b += 1) {
      if (i < dataBlocks[b].length) {
        result[pos] = dataBlocks[b][i];
        pos += 1;
      }
    }
  }
  for (let i = 0; i < spec.ecPerBlock; i += 1) {
    for (let b = 0; b < totalBlocks; b += 1) {
      result[pos] = ecBlocks[b][i];
      pos += 1;
    }
  }
  return result;
}

function maskMatches(mask: number, r: number, c: number): boolean {
  switch (mask) {
    case 0: return (r + c) % 2 === 0;
    case 1: return r % 2 === 0;
    case 2: return c % 3 === 0;
    case 3: return (r + c) % 3 === 0;
    case 4: return (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0;
    case 5: return ((r * c) % 2) + ((r * c) % 3) === 0;
    case 6: return (((r * c) % 2) + ((r * c) % 3)) % 2 === 0;
    default: return (((r + c) % 2) + ((r * c) % 3)) % 2 === 0;
  }
}

function formatInfoBitsM(mask: number): number {
  // EC Level M indicator is 00; format data = (00 << 3) | mask = mask.
  let rem = mask << 10;
  for (let i = 4; i >= 0; i -= 1) {
    if ((rem >>> (i + 10)) & 1) rem ^= 0x537 << i;
  }
  return ((mask << 10) | rem) ^ 0x5412;
}

function versionInfoBits(version: number): number {
  let rem = version << 12;
  for (let i = 5; i >= 0; i -= 1) {
    if ((rem >>> (i + 12)) & 1) rem ^= 0x1f25 << i;
  }
  return (version << 12) | rem;
}

function writeFormatInfo(modules: Uint8Array, size: number, mask: number): void {
  const bits = formatInfoBitsM(mask);
  const set = (r: number, c: number, bitIdx: number) => {
    modules[r * size + c] = (bits >>> bitIdx) & 1;
  };

  // Copy 1: around top-left finder.
  for (let i = 0; i <= 5; i += 1) set(8, i, 14 - i);
  set(8, 7, 8);
  set(8, 8, 7);
  set(7, 8, 6);
  for (let i = 0; i <= 5; i += 1) set(5 - i, 8, 5 - i);

  // Copy 2: bottom-left column & top-right row.
  for (let i = 0; i <= 6; i += 1) set(size - 1 - i, 8, 14 - i);
  for (let i = 0; i <= 7; i += 1) set(8, size - 8 + i, 7 - i);
}

function evaluatePenalty(modules: Uint8Array, size: number): number {
  let penalty = 0;
  let darkCount = 0;

  // N1: consecutive runs of 5+ same-color modules (rows and columns).
  for (let r = 0; r < size; r += 1) {
    let rowRun = 1;
    let colRun = 1;
    for (let c = 0; c < size; c += 1) {
      const cell = modules[r * size + c];
      if (cell) darkCount += 1;
      if (c > 0) {
        if (cell === modules[r * size + (c - 1)]) {
          rowRun += 1;
          if (rowRun === 5) penalty += 3;
          else if (rowRun > 5) penalty += 1;
        } else {
          rowRun = 1;
        }
        if (modules[c * size + r] === modules[(c - 1) * size + r]) {
          colRun += 1;
          if (colRun === 5) penalty += 3;
          else if (colRun > 5) penalty += 1;
        } else {
          colRun = 1;
        }
      }
    }
  }

  // N2: 2x2 blocks of the same color.
  for (let r = 0; r < size - 1; r += 1) {
    for (let c = 0; c < size - 1; c += 1) {
      const v = modules[r * size + c];
      if (
        v === modules[r * size + c + 1] &&
        v === modules[(r + 1) * size + c] &&
        v === modules[(r + 1) * size + c + 1]
      ) {
        penalty += 3;
      }
    }
  }

  // N3: finder-like 1:1:3:1:1 patterns with 4-module quiet side.
  const isPattern = (get: (i: number) => number, start: number): boolean => {
    const a =
      get(start) === 1 && get(start + 1) === 0 && get(start + 2) === 1 &&
      get(start + 3) === 1 && get(start + 4) === 1 && get(start + 5) === 0 &&
      get(start + 6) === 1 && get(start + 7) === 0 && get(start + 8) === 0 &&
      get(start + 9) === 0 && get(start + 10) === 0;
    const b =
      get(start) === 0 && get(start + 1) === 0 && get(start + 2) === 0 &&
      get(start + 3) === 0 && get(start + 4) === 1 && get(start + 5) === 0 &&
      get(start + 6) === 1 && get(start + 7) === 1 && get(start + 8) === 1 &&
      get(start + 9) === 0 && get(start + 10) === 1;
    return a || b;
  };

  for (let r = 0; r < size; r += 1) {
    for (let c = 0; c <= size - 11; c += 1) {
      if (isPattern((i) => modules[r * size + i], c)) penalty += 40;
      if (isPattern((i) => modules[i * size + r], c)) penalty += 40;
    }
  }

  // N4: dark/light module balance deviation from 50%.
  const pct = (darkCount * 100) / (size * size);
  const k = Math.floor(Math.abs(pct - 50) / 5);
  penalty += k * 10;

  return penalty;
}

export interface QrMatrix {
  version: number;
  size: number;
  modules: Uint8Array;
}

/** Generate an ISO/IEC 18004 QR Code matrix (ECC Level M, Byte mode, Versions 1–10). */
export function encodeQrMatrix(value: string): QrMatrix {
  const bytes = new TextEncoder().encode(value);
  const spec = selectSpec(bytes.length);
  const size = spec.version * 4 + 17;
  const base = new Uint8Array(size * size);
  const isFunc = new Uint8Array(size * size);

  const setFunc = (r: number, c: number, dark: boolean) => {
    if (r < 0 || r >= size || c < 0 || c >= size) return;
    base[r * size + c] = dark ? 1 : 0;
    isFunc[r * size + c] = 1;
  };

  // 1. Finder patterns (7x7) + 1-module white separators.
  const placeFinder = (top: number, left: number) => {
    for (let dr = -1; dr <= 7; dr += 1) {
      for (let dc = -1; dc <= 7; dc += 1) {
        const r = top + dr;
        const c = left + dc;
        if (r < 0 || r >= size || c < 0 || c >= size) continue;
        const inOuter = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6;
        const onBorder = dr === 0 || dr === 6 || dc === 0 || dc === 6;
        const inCenter = dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4;
        setFunc(r, c, inOuter && (onBorder || inCenter));
      }
    }
  };
  placeFinder(0, 0);
  placeFinder(0, size - 7);
  placeFinder(size - 7, 0);

  // 2. Timing patterns.
  for (let i = 8; i < size - 8; i += 1) {
    setFunc(6, i, i % 2 === 0);
    setFunc(i, 6, i % 2 === 0);
  }

  // 3. Alignment patterns (Version 2+).
  for (const rCenter of spec.align) {
    for (const cCenter of spec.align) {
      const overlapsFinder =
        (rCenter < 9 && cCenter < 9) ||
        (rCenter < 9 && cCenter > size - 10) ||
        (rCenter > size - 10 && cCenter < 9);
      if (overlapsFinder) continue;
      for (let dr = -2; dr <= 2; dr += 1) {
        for (let dc = -2; dc <= 2; dc += 1) {
          const dist = Math.max(Math.abs(dr), Math.abs(dc));
          setFunc(rCenter + dr, cCenter + dc, dist !== 1);
        }
      }
    }
  }

  // 4. Reserve format information modules + always-dark module.
  for (let i = 0; i <= 8; i += 1) {
    if (i !== 6) {
      setFunc(8, i, false);
      setFunc(i, 8, false);
    }
  }
  for (let i = 0; i < 8; i += 1) {
    setFunc(8, size - 1 - i, false);
  }
  for (let i = 0; i < 7; i += 1) {
    setFunc(size - 1 - i, 8, false);
  }
  setFunc(size - 8, 8, true);

  // 5. Version information blocks (Version 7+).
  if (spec.version >= 7) {
    const vBits = versionInfoBits(spec.version);
    for (let i = 0; i < 18; i += 1) {
      const dark = Boolean((vBits >>> i) & 1);
      const r = Math.floor(i / 3);
      const c = size - 11 + (i % 3);
      setFunc(r, c, dark);
      setFunc(c, r, dark);
    }
  }

  // 6. Place interleaved data + EC codewords in zigzag strips.
  const dataCodewords = encodeDataCodewords(bytes, spec);
  const codewords = interleaveCodewords(dataCodewords, spec);
  const totalPayloadBits = codewords.length * 8;
  let bitIndex = 0;
  let upward = true;

  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5;
    for (let step = 0; step < size; step += 1) {
      const r = upward ? size - 1 - step : step;
      for (let dx = 0; dx < 2; dx += 1) {
        const c = right - dx;
        if (isFunc[r * size + c]) continue;
        let bit = 0;
        if (bitIndex < totalPayloadBits) {
          bit = (codewords[bitIndex >>> 3] >>> (7 - (bitIndex & 7))) & 1;
          bitIndex += 1;
        }
        base[r * size + c] = bit;
      }
    }
    upward = !upward;
  }

  // 7. Select optimal mask (0..7) by ISO/IEC 18004 penalty score.
  let bestModules = base;
  let bestPenalty = Number.POSITIVE_INFINITY;

  for (let mask = 0; mask < 8; mask += 1) {
    const candidate = new Uint8Array(base);
    for (let r = 0; r < size; r += 1) {
      for (let c = 0; c < size; c += 1) {
        const idx = r * size + c;
        if (!isFunc[idx] && maskMatches(mask, r, c)) {
          candidate[idx] ^= 1;
        }
      }
    }
    writeFormatInfo(candidate, size, mask);
    const penalty = evaluatePenalty(candidate, size);
    if (penalty < bestPenalty) {
      bestPenalty = penalty;
      bestModules = candidate;
    }
  }

  return { version: spec.version, size, modules: bestModules };
}

function buildSvgPath(modules: Uint8Array, size: number, quietZone: number): string {
  const parts: string[] = [];
  for (let r = 0; r < size; r += 1) {
    let c = 0;
    while (c < size) {
      if (!modules[r * size + c]) {
        c += 1;
        continue;
      }
      const start = c;
      while (c < size && modules[r * size + c]) c += 1;
      const run = c - start;
      parts.push(`M${start + quietZone} ${r + quietZone}h${run}v1h-${run}z`);
    }
  }
  return parts.join('');
}

export interface QrCodeSvgProps {
  value: string;
  size?: number;
  label?: string;
  className?: string;
}

export function QrCodeSvg({ value, size = 224, label, className = '' }: QrCodeSvgProps) {
  const { viewBoxSize, pathData } = useMemo(() => {
    const quietZone = 4;
    const qr = encodeQrMatrix(value);
    return {
      viewBoxSize: qr.size + quietZone * 2,
      pathData: buildSvgPath(qr.modules, qr.size, quietZone),
    };
  }, [value]);

  return (
    <svg
      role="img"
      aria-label={label ?? 'QR code'}
      width={size}
      height={size}
      viewBox={`0 0 ${viewBoxSize} ${viewBoxSize}`}
      shapeRendering="crispEdges"
      className={className}
    >
      <rect width={viewBoxSize} height={viewBoxSize} fill="#FFFFFF" />
      <path d={pathData} fill="#000000" />
    </svg>
  );
}
