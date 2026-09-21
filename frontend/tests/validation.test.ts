import { beforeEach, describe, expect, it, vi } from "vitest";
import { isFundCode, parseDate, parseNav, parseNumber, parseTimestamp } from "../src/api/validation";

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-09-09T08:00:00Z"));
});

describe("remote data validation", () => {
  it.each([undefined, null, "", " ", "--", "NaN", "Infinity", Infinity, NaN, true, {}, [], "0x10", "1%"])(
    "does not coerce invalid number %j into zero", (value) => expect(parseNumber(value)).toBeNull()
  );
  it.each([0, "0", "0.00", "-0"])("keeps a valid zero percentage %j", (value) => {
    expect(parseNumber(value)).not.toBeNull();
    expect(parseNav(value)).toBeNull();
  });
  it("accepts decimal NAV and signed changes but not negative NAV", () => {
    expect(parseNav(" 4.1192 ")).toBe(4.1192);
    expect(parseNumber("-0.63")).toBe(-0.63);
    expect(parseNumber("+1.20")).toBe(1.2);
    expect(parseNav(-1)).toBeNull();
  });
  it.each(["11001", "1100111", "１１００１１", "١١٠٠١١", "110011 ", " 110011", "11001a", "110011\n", "110011\r", "110011\u2028"])(
    "requires exactly six ASCII digits: %s", (code) => expect(isFundCode(code)).toBe(false)
  );
  it("validates real dates and timestamp ranges, including search midnight timestamps", () => {
    expect(isFundCode("000001")).toBe(true);
    expect(parseDate("2026-09-09")).toBe("2026-09-09");
    expect(parseDate("2026-09-09 00:00:00")).toBe("2026-09-09");
    expect(parseDate("2026-02-30")).toBeNull();
    expect(parseDate("2026-09-10")).toBeNull();
    expect(parseTimestamp("2026-09-09 25:00")).toBeNull();
  });

  it.each(["2026-09-09 16:00:01", "2026-09-09 16:01", "2026-09-09 23:59:59"])(
    "rejects same-day future China timestamps: %s", (time) => {
      expect(parseTimestamp(time)).toBeNull();
    }
  );

  it.each(["2026-09-09 15:59:59", "2026-09-09 16:00", "2026-09-09 16:00:00"])(
    "accepts past or exactly-current timestamps with an explicit China offset: %s", (time) => {
      const parse = vi.spyOn(Date, "parse");
      expect(parseTimestamp(time)).toBe(time);
      expect(parse).toHaveBeenCalledWith(`${time.replace(" ", "T")}+08:00`);
    }
  );

  it("uses the China day boundary even when UTC is still on the previous day", () => {
    vi.setSystemTime(new Date("2026-09-08T16:00:00Z"));
    expect(parseTimestamp("2026-09-08 23:59:59")).toBe("2026-09-08 23:59:59");
    expect(parseTimestamp("2026-09-09 00:00")).toBe("2026-09-09 00:00");
    expect(parseTimestamp("2026-09-09 00:00:00")).toBe("2026-09-09 00:00:00");
    expect(parseTimestamp("2026-09-09 00:00:01")).toBeNull();
    expect(parseTimestamp("2026-09-09 00:01")).toBeNull();
  });

  it.each(["2026-02-30 12:00", "2026-09-09 12:60", "2026-09-09 12:00:60"])(
    "still rejects invalid calendar dates and clock fields: %s", (time) => {
      expect(parseTimestamp(time)).toBeNull();
    }
  );
});