"""指纹注入脚本生成器 + CDP 侧的 Emulation 设置。

分两层：
  1) CDP Emulation（时区 / locale / UA-CH / 屏幕与窗口尺寸 / dpr）——浏览器内核级，最稳。
  2) JS 注入（navigator / screen / WebGL / Canvas / Audio / webdriver）——用
     Page.addScriptToEvaluateOnNewDocument 在页面脚本之前安装。
"""

from __future__ import annotations

import json
import re
from typing import Any

from .models import Fingerprint


# ---------------------------------------------------------------- 脚本生成
def build_js(fp: Fingerprint) -> str:
    cfg = {
        "userAgent": fp.user_agent,
        "platform": fp.platform,
        "language": fp.language,
        "languages": list(fp.languages),
        "webdriver": fp.spoof_webdriver,
        "hardwareConcurrency": fp.hardware_concurrency if fp.spoof_hardware else None,
        "deviceMemory": fp.device_memory if fp.spoof_hardware else None,
        "screen": {
            "width": fp.screen.width,
            "height": fp.screen.height,
            "availWidth": fp.screen.width,
            "availHeight": max(1, fp.screen.height - fp.screen.avail_height_offset),
            "colorDepth": fp.screen.color_depth,
            "pixelDepth": fp.screen.color_depth,
        } if fp.spoof_screen else None,
        "window": {"outerWidth": fp.window.width, "outerHeight": fp.window.height},
        "dpr": fp.device_pixel_ratio,
        "webgl": {
            "vendor": fp.webgl.vendor,
            "renderer": fp.webgl.renderer,
            "seed": fp.webgl_seed,
        },
        "canvas": {
            "mode": fp.canvas_mode,
            "seed": fp.canvas_seed,
            "strength": fp.canvas_strength,
        },
        "audio": {"mode": fp.audio_mode, "seed": fp.audio_seed},
    }
    payload = json.dumps(cfg, ensure_ascii=False)
    return _JS_TEMPLATE.replace("__OB_CFG__", payload)


_JS_TEMPLATE = r"""
(function () {
  'use strict';
  try {
    if (window.__obFpInstalled) return;
    Object.defineProperty(window, '__obFpInstalled', { value: true, enumerable: false, configurable: false });
  } catch (e) { return; }

  var P = __OB_CFG__;
  var SLOT = '__ob_fp_v1';

  function defGetter(proto, prop, value) {
    if (!proto) return;
    try {
      var d = Object.getOwnPropertyDescriptor(proto, prop);
      Object.defineProperty(proto, prop, {
        get: function () { return value; },
        configurable: true,
        enumerable: d ? !!d.enumerable : true,
      });
    } catch (e) {}
  }

  function defGetterFn(proto, prop, fn) {
    if (!proto) return;
    try {
      var d = Object.getOwnPropertyDescriptor(proto, prop);
      Object.defineProperty(proto, prop, {
        get: fn,
        configurable: true,
        enumerable: d ? !!d.enumerable : true,
      });
    } catch (e) {}
  }

  /* ---------------- navigator ---------------- */
  var NavProto = Object.getPrototypeOf(navigator);
  defGetter(NavProto, 'userAgent', P.userAgent);
  defGetter(NavProto, 'platform', P.platform);
  defGetter(NavProto, 'language', P.language);
  var langArr = Object.freeze(P.languages.slice());
  defGetter(NavProto, 'languages', langArr);
  if (P.webdriver) {
    defGetter(NavProto, 'webdriver', undefined);
  }
  if (P.hardwareConcurrency != null) {
    defGetter(NavProto, 'hardwareConcurrency', P.hardwareConcurrency);
  }
  if (P.deviceMemory != null) {
    defGetter(NavProto, 'deviceMemory', P.deviceMemory);
  }

  /* ---------------- screen ---------------- */
  if (P.screen) {
    var S = P.screen;
    var Sp = window.Screen ? Screen.prototype : null;
    defGetter(Sp, 'width', S.width);
    defGetter(Sp, 'height', S.height);
    defGetter(Sp, 'availWidth', S.availWidth);
    defGetter(Sp, 'availHeight', S.availHeight);
    defGetter(Sp, 'colorDepth', S.colorDepth);
    defGetter(Sp, 'pixelDepth', S.pixelDepth);
  }

  /* ---------------- window 尺寸 / dpr ---------------- */
  try {
    // outer* / devicePixelRatio 是 window 自身属性，直接在实例上定义
    var winTargets = [window, Object.getPrototypeOf(window)];
    if (P.window) {
      winTargets.forEach(function (t) {
        defGetter(t, 'outerWidth', P.window.outerWidth);
        defGetter(t, 'outerHeight', P.window.outerHeight);
        defGetter(t, 'screenX', 0);
        defGetter(t, 'screenY', 0);
      });
    }
    winTargets.forEach(function (t) { defGetter(t, 'devicePixelRatio', P.dpr); });
  } catch (e) {}

  /* ---------------- PRNG ---------------- */
  function fnv1a(bytes) {
    var h = 0x811c9dc5;
    for (var i = 0; i < bytes.length; i++) {
      h ^= bytes[i];
      h = Math.imul(h, 0x01000193);
    }
    return h >>> 0;
  }
  function mulberry32(a) {
    a = a >>> 0;
    return function () {
      a = (a + 0x6D2B79F5) >>> 0;
      var t = a;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  /* ---------------- WebGL ---------------- */
  (function () {
    var protoNames = ['WebGLRenderingContext', 'WebGL2RenderingContext'];
    for (var i = 0; i < protoNames.length; i++) {
      var C = window[protoNames[i]];
      if (!C || !C.prototype) continue;
      var orig = C.prototype.getParameter;
      if (!orig || orig.__obWrapped) continue;
      var wrapped = function (p) {
        if (p === 37445) return P.webgl.vendor;
        if (p === 37446) return P.webgl.renderer;
        return orig.call(this, p);
      };
      wrapped.__obWrapped = true;
      try { C.prototype.getParameter = wrapped; } catch (e) {}
    }
  })();

  /* ---------------- Canvas ---------------- */
  if (P.canvas && P.canvas.mode !== 'off') {
    var MODE = P.canvas.mode;
    var CSEED = (P.canvas.seed | 0) >>> 0;
    var CSTR = Math.max(1, P.canvas.strength | 0);

    function perturbBytes(bytes) {
      var h = (fnv1a(bytes) ^ CSEED) >>> 0;
      var rnd = mulberry32(h);
      var n = bytes.length;
      var count = Math.max(1, Math.min(4096, Math.floor(n * 0.0005 * CSTR)));
      for (var i = 0; i < count; i++) {
        var idx = Math.floor(rnd() * n);
        // 只动 RGB 三个通道，尽量不碰 alpha
        if (idx % 4 === 3) idx -= 1;
        var delta = (rnd() < 0.5 ? 1 : -1) * (1 + Math.floor(rnd() * CSTR));
        bytes[idx] = (bytes[idx] + delta + 256) & 0xFF;
      }
    }

    function noisyCopy(canvas) {
      var w = canvas.width, h = canvas.height;
      if (!w || !h) return null;
      var tmp = document.createElement('canvas');
      tmp.width = w; tmp.height = h;
      var ctx = tmp.getContext('2d', { willReadFrequently: true });
      if (!ctx) return null;
      ctx.drawImage(canvas, 0, 0);
      var img = ctx.getImageData(0, 0, w, h);
      perturbBytes(img.data);
      ctx.putImageData(img, 0, 0);
      return tmp;
    }

    if (MODE === 'export' || MODE === 'full') {
      var origToDataURL = HTMLCanvasElement.prototype.toDataURL;
      if (origToDataURL && !origToDataURL.__obWrapped) {
        var wrappedToDataURL = function () {
          try {
            var tmp = noisyCopy(this);
            if (tmp) return origToDataURL.apply(tmp, arguments);
          } catch (e) {}
          return origToDataURL.apply(this, arguments);
        };
        wrappedToDataURL.__obWrapped = true;
        try { HTMLCanvasElement.prototype.toDataURL = wrappedToDataURL; } catch (e) {}
      }
      var origToBlob = HTMLCanvasElement.prototype.toBlob;
      if (origToBlob && !origToBlob.__obWrapped) {
        var wrappedToBlob = function (cb, type, quality) {
          var self = this;
          try {
            var tmp = noisyCopy(self);
            if (tmp) return origToBlob.call(tmp, cb, type, quality);
          } catch (e) {}
          return origToBlob.call(self, cb, type, quality);
        };
        wrappedToBlob.__obWrapped = true;
        try { HTMLCanvasElement.prototype.toBlob = wrappedToBlob; } catch (e) {}
      }
    }

    if (MODE === 'full' && window.CanvasRenderingContext2D) {
      var origGID = CanvasRenderingContext2D.prototype.getImageData;
      if (origGID && !origGID.__obWrapped) {
        var wrappedGID = function () {
          var img = origGID.apply(this, arguments);
          try { perturbBytes(img.data); } catch (e) {}
          return img;
        };
        wrappedGID.__obWrapped = true;
        try { CanvasRenderingContext2D.prototype.getImageData = wrappedGID; } catch (e) {}
      }
    }
  }

  /* ---------------- Audio ---------------- */
  if (P.audio && P.audio.mode === 'on') {
    var ASEED = (P.audio.seed | 0) >>> 0;
    if (window.AudioBuffer && window.AudioBuffer.prototype) {
      var origGetChannelData = AudioBuffer.prototype.getChannelData;
      if (origGetChannelData && !origGetChannelData.__obWrapped) {
        var touched = new WeakSet();
        var wrappedGetChannelData = function (channel) {
          var arr = origGetChannelData.call(this, channel);
          try {
            if (!touched.has(arr)) {
              touched.add(arr);
              var rnd = mulberry32((ASEED ^ ((arr.length * 2654435761) >>> 0) ^ (channel + 1)) >>> 0);
              var n = Math.max(1, Math.min(8, arr.length));
              for (var i = 0; i < n; i++) {
                var idx = Math.floor(rnd() * arr.length);
                arr[idx] = arr[idx] + (rnd() < 0.5 ? 1 : -1) * 1e-6;
              }
            }
          } catch (e) {}
          return arr;
        };
        wrappedGetChannelData.__obWrapped = true;
        try { AudioBuffer.prototype.getChannelData = wrappedGetChannelData; } catch (e) {}
      }
    }
    if (window.AnalyserNode && window.AnalyserNode.prototype) {
      ['getFloatFrequencyData', 'getByteFrequencyData'].forEach(function (name) {
        var orig = AnalyserNode.prototype[name];
        if (!orig || orig.__obWrapped) return;
        var wrapped = function (arr) {
          orig.call(this, arr);
          try {
            var rnd = mulberry32((ASEED ^ (arr.length * 2246822519)) >>> 0);
            for (var i = 0; i < Math.min(4, arr.length); i++) {
              var idx = Math.floor(rnd() * arr.length);
              arr[idx] = arr[idx] + (rnd() < 0.5 ? 1 : -1) * (typeof arr[idx] === 'number' && arr.BYTES_PER_ELEMENT === 1 ? 1 : 1e-6);
            }
          } catch (e) {}
          return arr;
        };
        wrapped.__obWrapped = true;
        try { AnalyserNode.prototype[name] = wrapped; } catch (e) {}
      });
    }
  }
})();
"""


# ---------------------------------------------------------------- CDP 侧
def _parse_chrome_major(ua: str) -> str:
    m = re.search(r"Chrome/(\d+)", ua) or re.search(r"Chromium/(\d+)", ua)
    return m.group(1) if m else "159"


def ua_metadata(fp: Fingerprint) -> dict[str, Any]:
    major = _parse_chrome_major(fp.user_agent)
    full = major + ".0.0.0"
    ua = fp.user_agent
    if "Edg/" in ua:
        brands = [
            {"brand": "Chromium", "version": major},
            {"brand": "Google Chrome", "version": major},
            {"brand": "Microsoft Edge", "version": major},
            {"brand": "Not_A Brand", "version": "24"},
        ]
    elif "Chrome/" in ua:
        brands = [
            {"brand": "Google Chrome", "version": major},
            {"brand": "Chromium", "version": major},
            {"brand": "Not_A Brand", "version": "24"},
        ]
    else:
        brands = [{"brand": "Not_A Brand", "version": "24"}]
    meta: dict[str, Any] = {
        "brands": brands,
        "fullVersionList": [{"brand": b["brand"], "version": full} for b in brands if b["brand"] != "Not_A Brand"],
        "platform": fp.ua_platform,
        "platformVersion": fp.ua_platform_version,
        "architecture": "x86",
        "model": "",
        "mobile": False,
    }
    return meta


def apply_emulation(cdp, fp: Fingerprint, native: bool = False, only: set[str] | None = None) -> dict[str, str]:
    """应用 Emulation 设置，返回 {命令: 状态}。单条失败不影响其它。

    native=True 时只做内核不覆盖的两项（metrics：screen/dpr），
    UA / 语言 / 时区交给内核参数。
    """
    results: dict[str, str] = {}

    def run(name: str, method: str, params: dict[str, Any]) -> None:
        if only is not None and name not in only:
            return
        try:
            cdp.send(method, params)
            results[name] = "ok"
        except Exception as exc:
            results[name] = f"fail: {exc}"

    run(
        "ua",
        "Emulation.setUserAgentOverride",
        {
            "userAgent": fp.user_agent,
            "acceptLanguage": fp.locale,
            "platform": fp.platform,
            "userAgentMetadata": ua_metadata(fp),
        },
    )
    run("timezone", "Emulation.setTimezoneOverride", {"timezoneId": fp.timezone})
    run("locale", "Emulation.setLocaleOverride", {"locale": fp.locale})
    run(
        "metrics",
        "Emulation.setDeviceMetricsOverride",
        {
            "width": fp.window.width,
            "height": fp.window.height,
            "deviceScaleFactor": fp.device_pixel_ratio,
            "mobile": False,
            "screenWidth": fp.screen.width,
            "screenHeight": fp.screen.height,
        },
    )
    return results


def install_js(cdp, fp: Fingerprint) -> str | None:
    """在新建文档上安装注入脚本；返回 identifier。"""
    js = build_js(fp)
    r = cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": js})
    return r.get("identifier")


# ---------------------------------------------------------------- 自检脚本
FINGERPRINT_PROBE_JS = r"""
(() => {
  const out = {};
  try { out.userAgent = navigator.userAgent; } catch (e) {}
  try { out.platform = navigator.platform; } catch (e) {}
  try { out.language = navigator.language; } catch (e) {}
  try { out.languages = Array.from(navigator.languages); } catch (e) {}
  try { out.webdriver = navigator.webdriver; } catch (e) {}
  try { out.hardwareConcurrency = navigator.hardwareConcurrency; } catch (e) {}
  try { out.deviceMemory = navigator.deviceMemory; } catch (e) {}
  try { out.window = { outerWidth: window.outerWidth, outerHeight: window.outerHeight, innerWidth: window.innerWidth, innerHeight: window.innerHeight, screenX: window.screenX, screenY: window.screenY }; } catch (e) {}
  try { out.screen = { width: screen.width, height: screen.height, availWidth: screen.availWidth, availHeight: screen.availHeight, colorDepth: screen.colorDepth, pixelDepth: screen.pixelDepth }; } catch (e) {}
  try { out.devicePixelRatio = window.devicePixelRatio; } catch (e) {}
  try { out.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone; } catch (e) {}
  try { out.locale = Intl.DateTimeFormat().resolvedOptions().locale; } catch (e) {}
  try { out.timezoneOffset = new Date().getTimezoneOffset(); } catch (e) {}
  try {
    const c = document.createElement('canvas');
    c.width = 128; c.height = 64;
    const ctx = c.getContext('2d');
    ctx.fillStyle = '#f0f0f0'; ctx.fillRect(0, 0, 128, 64);
    ctx.fillStyle = '#123456'; ctx.font = '18px sans-serif'; ctx.fillText('OB fingerprint 指纹', 2, 28);
    out.canvasHash = (function (s) { let h = 0; for (let i = 0; i < s.length; i++) { h = (Math.imul(31, h) + s.charCodeAt(i)) | 0; } return (h >>> 0).toString(16) + ':' + s.length; })(c.toDataURL());
  } catch (e) { out.canvasError = String(e); }
  try {
    const c = document.createElement('canvas');
    const gl = c.getContext('webgl') || c.getContext('experimental-webgl');
    if (gl) {
      const dbg = gl.getExtension('WEBGL_debug_renderer_info');
      out.webgl = {
        vendor: dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
        renderer: dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
      };
    }
  } catch (e) { out.webglError = String(e); }
  return out;
})()
"""

# ---------------------------------------------------------------- 字体检测脚本
def build_font_audit_js(candidates: list[str]) -> str:
    """基于 offscreen Canvas measureText 检测宿主实际可用的字体列表。"""
    payload = json.dumps(list(candidates), ensure_ascii=False)
    return r"""
(() => {
  const candidates = __OB_FONTS__;
  const baseFonts = ['monospace', 'sans-serif', 'serif'];
  const text = 'mmmmmmmmmmlliWWWM0123456789中文测试';
  const size = '72px';
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  if (!ctx) return [];
  const baseWidths = {};
  for (const bf of baseFonts) {
    ctx.font = size + ' ' + bf;
    baseWidths[bf] = ctx.measureText(text).width;
  }
  const detected = [];
  for (const font of candidates) {
    let hit = false;
    for (const bf of baseFonts) {
      ctx.font = size + ' "' + font + '", ' + bf;
      if (ctx.measureText(text).width !== baseWidths[bf]) {
        hit = true;
        break;
      }
    }
    if (hit) detected.push(font);
  }
  return detected;
})()
""".replace("__OB_FONTS__", payload)
