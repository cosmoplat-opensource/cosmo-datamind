#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取 API 数据源的 HTTP 请求:校验目标地址,连接时再核对一次,拒绝链路本地等特殊地址(DR-259)。"""
import http.client
import ipaddress
import os
import re
import urllib.request


def _resolved_ips(host):
    """主机名 → 解析到的 IP 对象列表;解析不出返回 None(调用方按"不可达"处理)。"""
    import socket
    if not host: return None
    try:
        infos = socket.getaddrinfo(host.strip(), None)
    except Exception:
        return None
    out = []
    for _fam, _stp, _cn, _sa, sockaddr in infos:
        try:
            out.append(ipaddress.ip_address(sockaddr[0]))
        except ValueError:
            continue
    return out or None


# 严格模式:连私网/回环也一并禁止外联。默认**不开**,原因见 _check_fetch_url 的说明。
_STRICT_FETCH = (os.environ.get("DATAMIND_BLOCK_INTERNAL_FETCH", "") or "").lower() in ("1", "true", "yes")


def _check_fetch_url(url):
    """校验 API 数据源的请求地址，拒绝时返回原因，通过时返回 None。

    默认仅允许 HTTP 和 HTTPS，拒绝链路本地、未指定及保留地址。
    企业内网数据源可使用私网地址。启用 DATAMIND_BLOCK_INTERNAL_FETCH 后，
    还会拒绝私网和回环地址。
    """
    from urllib.parse import urlparse
    try:
        if not isinstance(url, str) or re.search(r"[\x00-\x20\x7f]", url):
            return "非法 URL"
        u = urlparse(url)
        if u.username is not None or u.password is not None or (u.port is not None and u.port == 0):
            return "URL 不允许内嵌凭据或无效端口"
    except ValueError:
        return "非法 URL"
    if u.scheme not in ("http", "https"): return "仅允许 http/https(其它协议可被用于读本地文件或探内网)"
    if not u.hostname: return "URL 缺少主机名"
    return _fetch_ip_error(_resolved_ips(u.hostname))


def _fetch_ip_error(ips):
    if ips is None: return "主机名无法解析,拒绝请求"
    # 回环单独放行再判其余:ipaddress 把 IPv6 回环 ::1 归入 is_reserved,
    # 若不先排除,凡用 localhost(解析出 ::1)登记的数据源都会被误拦 —— 而
    # 「自指向本机 API」恰是本功能最常见的正当用法(自带回归用例就是这么用的)。
    # 回环该不该拦由严格模式决定,不该由 IPv6 的地址分类顺带决定。
    ips = [getattr(ip, "ipv4_mapped", None) or ip for ip in ips]
    def _blocked(ip):
        if ip.is_loopback: return False
        return ip.is_link_local or ip.is_unspecified or ip.is_reserved or ip.is_multicast
    if any(_blocked(ip) for ip in ips):
        return "目标为链路本地/保留/多播等特殊地址(含云元数据端点),已按 SSRF 防护拒绝"
    if _STRICT_FETCH and any(not ip.is_global for ip in ips):
        return "严格模式(DATAMIND_BLOCK_INTERNAL_FETCH=1)下禁止访问内网/回环地址"
    return None


def _fetch_socket(address, timeout=12, source_address=None):
    """Validate once at connect time, then connect to that numeric address only."""
    import socket
    host, port = address
    ips = _resolved_ips(host)
    error = _fetch_ip_error(ips)
    if error:
        raise ValueError("SSRF: " + error)
    last_error = None
    for ip in ips:
        try:
            return socket.create_connection((str(ip), port), timeout, source_address)
        except OSError as exc:
            last_error = exc
    raise last_error or OSError("目标主机无可连接地址")


class _SafeFetchRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        error = _check_fetch_url(newurl)
        if error:
            raise ValueError("SSRF: " + error)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Keep the original HTTP Host and HTTPS SNI/certificate verification. Only the
# socket destination is pinned; no unchecked second hostname resolution occurs.
class _PinnedFetchConnection:
    def connect(self):
        self._create_connection = _fetch_socket
        super().connect()  # type: ignore[misc]


class _FetchHTTPConnection(_PinnedFetchConnection, http.client.HTTPConnection):
    pass


class _FetchHTTPSConnection(_PinnedFetchConnection, http.client.HTTPSConnection):
    pass


class _FetchHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_FetchHTTPConnection, req)


class _FetchHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_FetchHTTPSConnection, req, context=self._context)  # type: ignore[attr-defined]


def _open_api_url(url, timeout=12):
    error = _check_fetch_url(url)
    if error:
        raise ValueError("SSRF: " + error)
    # Environment proxies would resolve/connect outside this process's IP guard.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SafeFetchRedirect(),
                                        _FetchHTTPHandler(), _FetchHTTPSHandler())
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "DataMind/1.0"})
    return opener.open(req, timeout=timeout)
