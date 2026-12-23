# -*- coding: utf-8 -*-
"""WebUI 请求来源闸（CSRF / DNS-rebinding 的轻量防线）· 2026-12-01

借 dsh-degeneration-kit `eeab5be` 的 `isTrustedCaller()` 三件套（MIT）：
  ① `sec-fetch-site: cross-site` 直接拒；
  ② 带 Origin 时必须与 Host **同源**（host[:port] 完全一致）——挡 DNS rebinding；
  ③ 没有 Origin 的请求放行（只有浏览器会自动带 Origin，服务端/curl 不该被误伤）。

纯函数、无 IO：宿主没暴露 headers 时由调用方直接放行（老宿主优先可用性）。
"""
from __future__ import annotations


def _netloc(value: str) -> str:
    """把 `http://Host:port/path` 归一成 `host:port`（小写、去掉路径）。"""
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if "://" in text:
        scheme, rest = text.split("://", 1)
        if scheme not in ("http", "https"):
            return ""
        text = rest
    return text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]


def origin_trusted(host: str, origin: str, site: str) -> tuple[bool, str]:
    """判断一个浏览器请求是否可信。返回 (是否放行, 拒绝原因)。

    - `site` = `sec-fetch-site` 头；`cross-site` 一律拒。
    - `origin` 非空时必须与 `host` 同源；Origin 不是 http(s) 也拒。
    - `origin` 为空（不是浏览器发的）→ 放行。
    - `host` 为空（老宿主没给）→ 放行，避免把面板弄挂。
    """
    site_text = str(site or "").strip().lower()
    if site_text == "cross-site":
        return False, "跨站请求已拒绝"
    origin_text = str(origin or "").strip()
    if not origin_text:
        return True, ""
    origin_netloc = _netloc(origin_text)
    if not origin_netloc:
        return False, "来源不合法"
    host_netloc = _netloc(host) if "://" in str(host or "") else str(host or "").strip().lower()
    if not host_netloc:
        return True, ""
    if origin_netloc != host_netloc:
        return False, "跨站请求已拒绝（来源与主机不一致）"
    return True, ""
