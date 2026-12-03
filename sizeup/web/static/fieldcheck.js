// Field checks as you type: the apartment / suite (incidents.unit) and a phone number. The same rules as the server's
// sizeup/addrunit.py and sizeup/phone.py (the server is the source of truth: it validates every save again, and
// tests/test_field_vectors.py runs both against one list of cases). A field with a problem gets aria-invalid and the
// reason on hover; nothing is said on the panel itself.
"use strict";

window.FieldCheck = (() => {
  const DESIG = {
    apt: "Apt", apartment: "Apt", appt: "Apt", ap: "Apt", bsmt: "Bsmt", basement: "Bsmt", bldg: "Bldg", building: "Bldg", bld: "Bldg",
    dept: "Dept", department: "Dept", fl: "Fl", flr: "Fl", floor: "Fl", frnt: "Frnt", front: "Frnt", hngr: "Hngr", hanger: "Hngr",
    hangar: "Hngr", key: "Key", lbby: "Lbby", lobby: "Lbby", lot: "Lot", lowr: "Lowr", lower: "Lowr", lwr: "Lowr", ofc: "Ofc",
    office: "Ofc", ph: "Ph", penthouse: "Ph", pier: "Pier", rear: "Rear", rm: "Rm", room: "Rm", side: "Side", slip: "Slip",
    spc: "Spc", space: "Spc", stop: "Stop", ste: "Ste", suite: "Ste", suit: "Ste", trlr: "Trlr", trailer: "Trlr", trl: "Trlr",
    unit: "Unit", uppr: "Uppr", upper: "Uppr", upr: "Uppr",
  };
  const NO_ID = new Set(["Bsmt", "Frnt", "Lbby", "Lowr", "Ofc", "Ph", "Rear", "Side", "Uppr"]);
  const HINT = "Apt 3B, Unit 4, Ste 200, Fl 2, #5";
  const MAX_ID = 10;

  function ident(raw, what) {
    const id = raw.trim().replace(/^\.+|\.+$/g, "").toUpperCase();
    if (!id) throw new Error(`${what}: needs a number or letter (${HINT})`);
    if (id.length > MAX_ID) throw new Error(`${what}: ${MAX_ID} characters at most`);
    if (!/^[A-Z0-9]+(?:-[A-Z0-9]+)*$/.test(id)) throw new Error(`${what}: letters, numbers and hyphens only (${HINT})`);
    return id;
  }

  // -> the unit as stored ("Apt 3B"), "" for none; throws Error(message)
  function unit(text) {
    const t = String(text || "").replace(/,/g, " ").split(/\s+/).filter(Boolean).join(" ");
    if (!t) return "";
    if (t.length > 40) throw new Error(`unit: ${MAX_ID} characters after the designator (${HINT})`);
    let m = /^(\d{1,3})(?:st|nd|rd|th)\s+(?:fl|flr|floor)\.?$/i.exec(t);
    if (m) return `Fl ${ident(m[1], "unit")}`;
    if (t.startsWith("#")) return "#" + ident(t.slice(1).replace(/^[# ]+/, ""), "unit");
    m = /^([A-Za-z]+)\.?(?![A-Za-z])/.exec(t);
    const d = m ? DESIG[m[1].toLowerCase()] : undefined;
    if (!d) throw new Error(`unit: start with Apt, Unit, Ste, Fl, Rm... or # (${HINT})`);
    const rest = t.slice(m[0].length).trim().replace(/^#/, "").trim();
    if (!rest) {
      if (NO_ID.has(d)) return d;
      throw new Error(`unit: ${d} needs a number or letter (${HINT})`);
    }
    return `${d} ${ident(rest, "unit")}`;
  }

  const FORMAT = "e.g. (555) 555-0123";
  const EXT_MAX = 6;
  // -> "+15555550123" (" x45" after it for an extension), "" for none; throws Error(message)
  function phone(text) {
    let t = String(text || "").trim();
    if (!t) return "";
    if (t.length > 40) throw new Error(`phone: not a number, ${FORMAT}`);
    let ext = "";
    const m = /\s*(?:extension|ext\.?|x(?=\s*\d))(?![A-Za-z])\s*[:#.-]?\s*(\d+)\s*$/i.exec(t);
    if (m) {
      ext = m[1];
      t = t.slice(0, m.index).trim();
      if (ext.length > EXT_MAX) throw new Error(`phone: extension ${EXT_MAX} digits at most`);
    }
    if (/[^\d\s().+-]/.test(t)) throw new Error("phone: digits only, with ( ) - . and x for an extension");
    if (t.includes("+") && !t.startsWith("+")) throw new Error(`phone: + only at the start, ${FORMAT}`);
    let digits = t.replace(/[^0-9]/g, "");
    const plus = t.startsWith("+");
    if (plus && !digits.startsWith("1")) throw new Error(`phone: a US or Canada number, ${FORMAT}`);
    if (digits.length === 11 && digits.startsWith("1")) digits = digits.slice(1);
    else if (plus && digits.length !== 11) throw new Error(`phone: +1 and 10 digits, ${FORMAT}`);
    if (digits.length === 7) throw new Error(`phone: area code needed, ${FORMAT}`);
    if (digits.length !== 10) throw new Error(`phone: 10 digits, ${FORMAT}`);
    if ("01".includes(digits[0])) throw new Error("phone: area code can't start with 0 or 1");
    if ("01".includes(digits[3])) throw new Error("phone: exchange can't start with 0 or 1");
    return `+1${digits}` + (ext ? ` x${ext}` : "");
  }

  // "+15555550123 x45" -> "(555) 555-0123 x45"; anything else as it is
  function showPhone(stored) {
    const m = /^\+1(\d{3})(\d{3})(\d{4})(?: x(\d{1,6}))?$/.exec(String(stored || "").trim());
    return m ? `(${m[1]}) ${m[2]}-${m[3]}${m[4] ? ` x${m[4]}` : ""}` : String(stored || "").trim();
  }

  // Check an input as it is typed: aria-invalid and the reason as its hover text (the field's own title when fine).
  // `same`: the value the record already has (an old one that fails stays as it is: only a change is checked).
  function watch(input, fn, same) {
    if (!input) return;
    const base = input.title || "";
    const run = () => {
      let msg = "";
      if (!same || input.value.trim() !== String(same() || "").trim()) {
        try { fn(input.value); } catch (e) { msg = e.message; }
      }
      input.setAttribute("aria-invalid", msg ? "true" : "false");
      input.title = msg || base;
    };
    input.addEventListener("input", run);
    run();
    return run;
  }

  // Format a phone as it is typed. raw: the box's text; caret: its caret in raw. -> {text, caret, over}
  // Digits only are kept, shown "(203", "(203) 455", "(203) 455-5555"; a leading 1 / +1 is dropped (as showPhone shows a stored
  // number); after 10 digits only an extension marker (x, ext, #) is taken: " x123" (6 digits at most). `over`: digits left
  // out (more than 10, or a longer extension) -> "" or the reason.
  function formatPhone(raw, caret, opt = {}) {
    raw = String(raw || "");
    if (caret == null || caret > raw.length) caret = raw.length;
    const main = [], ext = [];                       // [{c, src}]: the digit and where in raw it came from
    let marker = -1, over = "", seen = 0;
    for (let i = 0; i < raw.length; i++) {
      const c = raw[i];
      if (/[0-9]/.test(c)) {
        if (marker >= 0) { if (ext.length < EXT_MAX) ext.push({ c, src: i }); else over = `phone: extension ${EXT_MAX} digits at most`; }
        else if (seen++ === 0 && c === "1" && opt.lead !== false) continue;                // the country code
        else if (main.length < 10) main.push({ c, src: i });
        else over = over || "phone: 10 digits, x for an extension";
      } else if (marker < 0 && (main.length === 10 || (opt.anyMarker && main.length)) && /[xXeE#]/.test(c)) marker = i;
    }
    const out = [];                                  // [{c, src}] src null: a separator
    const put = (s, src = null) => { for (const c of s) out.push({ c, src }); };
    main.forEach((d, k) => {
      if (k === 0) put("(");
      if (k === 3) put(") ");
      if (k === 6) put("-");
      out.push(d);
    });
    if (marker >= 0) { put(main.length ? " " : ""); out.push({ c: "x", src: marker }); ext.forEach(d => out.push(d)); }
    const text = out.map(o => o.c).join("");
    let at = 0;
    if (caret >= raw.length) at = text.length;
    else if (caret > 0) {
      const k = out.findLastIndex(o => o.src !== null && o.src < caret);
      at = k >= 0 ? k + 1 : out.findIndex(o => o.src !== null);
      if (at < 0) at = 0;
    }
    return { text, caret: at, over };
  }

  // Wire a phone box: format as you type (the caret stays; backspace over a separator takes the digit before it), then the
  // checks of watch(). A paste with too many digits is cut to 10 and flagged.
  function watchPhone(input, same) {
    if (!input) return;
    input.setAttribute("inputmode", "tel");
    let over = "", last = input.value;
    input.addEventListener("beforeinput", () => { last = input.value; });
    input.addEventListener("input", ev => {
      if (!(ev instanceof InputEvent) && !ev.isTrusted) return;       // a value set by the page itself is left as it is
      const type = ev instanceof InputEvent ? ev.inputType || "" : "insertFromPaste";   // autofill: like a paste
      const opt = { lead: !/\d/.test(last) || /^insertFromPaste|^insertFromDrop/.test(type), anyMarker: / x/.test(last) };
      let raw = input.value, caret = input.selectionStart;
      if (/^delete/.test(type) && caret != null && formatPhone(raw, caret, opt).text === last) {
        // only a separator went (")" "-" " "...) and the format put it back: the digit beside it goes instead
        const fwd = /Forward$/.test(type);
        let i = fwd ? caret : caret - 1;
        for (; i >= 0 && i < raw.length && !/\d/.test(raw[i]); i += fwd ? 1 : -1);
        if (i >= 0 && i < raw.length) { raw = raw.slice(0, i) + raw.slice(i + 1); caret = i; }
      }
      const f = formatPhone(raw, caret, opt);
      over = /^insertFromPaste|^insertFromDrop/.test(type) ? f.over : "";
      input.value = f.text;
      try { input.setSelectionRange(f.caret, f.caret); } catch (e) { /* not a text box */ }
      last = f.text;
    });
    return watch(input, text => {
      if (over) throw new Error(over);
      try { return phone(text); } catch (e) {
        const d = text.replace(/\D/g, "");
        if (d.length > 0 && "01".includes(d[0])) throw new Error("phone: area code can't start with 0 or 1");
        if (d.length > 3 && "01".includes(d[3])) throw new Error("phone: exchange can't start with 0 or 1");
        throw e;
      }
    }, same);
  }

  return { unit, phone, showPhone, formatPhone, watchPhone, watch };
})();
