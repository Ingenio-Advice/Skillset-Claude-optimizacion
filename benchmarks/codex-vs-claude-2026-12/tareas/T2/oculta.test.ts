import { test } from "node:test";
import assert from "node:assert/strict";
import { formatearPesos } from "../dinero.ts";
test("oculta: formatearPesos", () => {
  assert.equal(formatearPesos(0n), "$ 0");
  assert.equal(formatearPesos(5n), "$ 5");
  assert.equal(formatearPesos(999n), "$ 999");
  assert.equal(formatearPesos(1000n), "$ 1.000");
  assert.equal(formatearPesos(1234567n), "$ 1.234.567");
  assert.equal(formatearPesos(-1500n), "-$ 1.500");
  assert.equal(formatearPesos(-999n), "-$ 999");
  assert.equal(formatearPesos(100000n), "$ 100.000");
  assert.equal(formatearPesos(999999999999999999n), "$ 999.999.999.999.999.999");
  assert.equal(formatearPesos(-123456789012345678n), "-$ 123.456.789.012.345.678");
});
