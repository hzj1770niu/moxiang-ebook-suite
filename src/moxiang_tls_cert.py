# -*- coding: utf-8 -*-
"""运行时按当前局域网 IP 生成本地根 CA 与 TLS 叶证书（纯标准库，零新增依赖）。

背景：手机相机实时识别要求安全上下文，局域网内只能用 https://<LAN IP>:端口/。
Safari（iOS/iPadOS/macOS）对证书校验极严，之前的实现是「自签叶证书」：

  * Issuer=Subject、CA:FALSE —— iOS 的「设置 → 通用 → 关于本机 → 证书信任设置」
    只列根证书，叶证书永远无法被信任。用户每次只能点「访问该网站」拿临时例外，
    重开 Safari 就又弹「非私人连接」，形成死循环。
  * 有效期 3650 天 —— Apple 自 2020-09-01 要求 TLS 服务器证书有效期 ≤398 天，
    超期证书 Safari 持续拒绝，即使点了「访问该网站」也会反复弹回。

正确做法（本文件实现）：
  1. 生成固定的本地自签「根 CA」证书（CA:TRUE），手机只需安装并信任一次；
  2. 由该根 CA 签发含当前 LAN IP SAN 的「叶证书」，有效期 390 天（≤398），
     服务端提供 leaf + root 证书链；
  3. 提供 .mobileconfig 描述文件与 root.crt，供手机一键安装根证书；
  4. 按 IP 缓存叶证书、根 CA 固定不变，重启稳定；配合固定连接码，地址长期不变。

私钥复用内置 live_ocr_key.pem（PKCS#8），只签发证书、不生成新密钥，因此纯
Python 标准库即可完成（DER 编解码 + RSA PKCS#1 v1.5 SHA256 签名）。
"""
import base64
import datetime
import hashlib
import os
import plistlib
from pathlib import Path

_HERE = Path(__file__).resolve().parent
DEFAULT_KEY = _HERE / "data" / "live_ocr_key.pem"
ROOT_CN = "墨香本地根证书"
LEAF_DAYS = 390          # Apple 上限 398 天，留 8 天余量
ROOT_DAYS = 3650         # 根证书不受 398 天限制，固定一次长期可用
PAYLOAD_ID = "cn.moxiang.local-root"


# ---------- DER 编码 ----------
def _dlen(n):
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag, content):
    return bytes([tag]) + _dlen(len(content)) + content


def _seq(*items):
    return _tlv(0x30, b"".join(items))


def _setof(*items):
    return _tlv(0x31, b"".join(items))


def _int(n):
    b = n.to_bytes(max(1, (n.bit_length() + 7) // 8), "big")
    if b[0] & 0x80:
        b = b"\x00" + b
    return _tlv(0x02, b)


def _oid(dotted):
    parts = [int(x) for x in dotted.split(".")]
    out = bytearray([parts[0] * 40 + parts[1]])
    for p in parts[2:]:
        if p == 0:
            out.append(0)
            continue
        tmp = []
        while p:
            tmp.insert(0, p & 0x7F)
            p >>= 7
        for i, v in enumerate(tmp):
            out.append(v | (0x80 if i < len(tmp) - 1 else 0))
    return _tlv(0x06, bytes(out))


def _octet(b):
    return _tlv(0x04, b)


def _bool(v):
    return _tlv(0x01, b"\xff" if v else b"\x00")


def _null():
    return b"\x05\x00"


def _bitstr(b, unused=0):
    return _tlv(0x03, bytes([unused]) + b)


def _ctx(n, content, constructed=True):
    return _tlv((0xA0 | n) if constructed else (0x80 | n), content)


def _utc(dt):
    return _tlv(0x17, dt.strftime("%y%m%d%H%M%SZ").encode("ascii"))


def _read_tlv(buf, pos):
    tag = buf[pos]
    pos += 1
    l = buf[pos]
    pos += 1
    if l & 0x80:
        nb = l & 0x7F
        l = int.from_bytes(buf[pos:pos + nb], "big")
        pos += nb
    return tag, buf[pos:pos + l], pos + l


def _pem(der, label):
    b = base64.b64encode(der).decode("ascii")
    lines = "\n".join(b[i:i + 64] for i in range(0, len(b), 64))
    return "-----BEGIN %s-----\n%s\n-----END %s-----\n" % (label, lines, label)


def _der_of_pem(text):
    body = b"".join(l for l in text.encode("ascii").splitlines() if b"-----" not in l)
    return base64.b64decode(body)


# ---------- 私钥解析 ----------
def parse_private_key(pem_path):
    """解析 PKCS#8 PEM，返回 (n, e, d)。"""
    raw = Path(pem_path).read_bytes()
    body = b"".join(l for l in raw.splitlines() if b"-----" not in l)
    der = base64.b64decode(body)
    _, info, _ = _read_tlv(der, 0)
    p = 0
    _, _, p = _read_tlv(info, p)          # version
    _, _, p = _read_tlv(info, p)          # algorithm
    _, pk, p = _read_tlv(info, p)         # privateKey OCTET STRING
    _, rsa, _ = _read_tlv(pk, 0)
    q = 0
    _, _, q = _read_tlv(rsa, q)           # version
    _, nv, q = _read_tlv(rsa, q)
    _, ev, q = _read_tlv(rsa, q)
    _, dv, q = _read_tlv(rsa, q)
    return int.from_bytes(nv, "big"), int.from_bytes(ev, "big"), int.from_bytes(dv, "big")


def _rsa_sign_sha256(tbs, n, d):
    k = (n.bit_length() + 7) // 8
    digest = hashlib.sha256(tbs).digest()
    alg = _seq(_oid("2.16.840.1.101.3.4.2.1"), _null())  # sha256
    di = _seq(alg, _octet(digest))
    ps = k - len(di) - 3
    if ps < 8:
        raise ValueError("modulus too small")
    em = b"\x00\x01" + b"\xff" * ps + b"\x00" + di
    sig = pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")
    return sig


def _name(cn):
    return _seq(_setof(_seq(_oid("2.5.4.3"), _tlv(0x0C, cn.encode("utf-8")))))


def _validity(days):
    now = datetime.datetime.now(datetime.timezone.utc)
    return _seq(_utc(now - datetime.timedelta(days=1)),
                _utc(now + datetime.timedelta(days=days)))


def _serial():
    return int.from_bytes(os.urandom(16), "big") | 1


def _pub_parts(n, e):
    rsa_pub = _seq(_int(n), _int(e))
    spki = _seq(_seq(_oid("1.2.840.113549.1.1.1"), _null()), _bitstr(rsa_pub))
    return rsa_pub, spki, hashlib.sha1(rsa_pub).digest()


SIG_ALG = _seq(_oid("1.2.840.113549.1.1.11"), _null())  # sha256WithRSAEncryption


def build_root_ca(n, e, d, days=ROOT_DAYS):
    """构造自签根 CA 证书（CA:TRUE），返回 PEM 字符串。

    只有根证书能出现在 iOS「证书信任设置」里；手机安装并信任一次后，
    由它签发的所有叶证书都不再触发「非私人连接」。
    """
    _, spki, ski = _pub_parts(n, e)
    exts = _seq(
        _seq(_oid("2.5.29.19"), _bool(True), _octet(_seq(_bool(True)))),  # CA:TRUE critical
        _seq(_oid("2.5.29.15"), _bool(True), _octet(_bitstr(b"\x06", 1))),  # keyCertSign+cRLSign
        _seq(_oid("2.5.29.14"), _octet(_octet(ski))),                        # SKI
    )
    subject = _name(ROOT_CN)
    tbs = _seq(
        _ctx(0, _int(2)),
        _int(_serial()),
        SIG_ALG,
        subject,
        _validity(days),
        subject,                        # issuer == subject（自签根）
        spki,
        _ctx(3, exts),
    )
    sig = _rsa_sign_sha256(tbs, n, d)
    return _pem(_seq(tbs, SIG_ALG, _bitstr(sig)), "CERTIFICATE")


def build_cert(ip, n, e, d, key_pem=None, days=LEAF_DAYS):
    """由本地根 CA 签发含当前 LAN IP 的叶证书，返回 PEM 字符串。

    关键：issuer 必须是根 CA 的 subject，不能自签；有效期必须 ≤398 天；
    SAN 必须是 iPAddress 类型（0x87），不能用 DNS 名写 IP 字符串。
    """
    ipb = bytes(int(x) for x in ip.split("."))
    if len(ipb) != 4:
        raise ValueError("bad ipv4: %s" % ip)
    san = _seq(
        _tlv(0x87, ipb),                 # iPAddress: 当前 LAN IP
        _tlv(0x87, b"\x7f\x00\x00\x01"),  # 127.0.0.1
        _tlv(0x82, b"localhost"),         # DNS
        _tlv(0x82, b"moxiang-live.local"),
    )
    _, spki, ski = _pub_parts(n, e)
    exts = _seq(
        _seq(_oid("2.5.29.17"), _octet(san)),                                  # SAN
        _seq(_oid("2.5.29.19"), _bool(True), _octet(_seq())),                  # CA:FALSE critical
        _seq(_oid("2.5.29.15"), _bool(True), _octet(_bitstr(b"\xa0", 5))),     # digitalSignature+keyEncipherment
        _seq(_oid("2.5.29.37"), _octet(_seq(_oid("1.3.6.1.5.5.7.3.1")))),      # EKU serverAuth
        _seq(_oid("2.5.29.14"), _octet(_octet(ski))),                          # SKI
        _seq(_oid("2.5.29.35"), _octet(_seq(_ctx(0, ski, constructed=False)))),  # AKI -> 根 CA
    )
    issuer = _name(ROOT_CN)
    subject = _name(ip)
    tbs = _seq(
        _ctx(0, _int(2)),
        _int(_serial()),
        SIG_ALG,
        issuer,
        _validity(days),
        subject,
        spki,
        _ctx(3, exts),
    )
    sig = _rsa_sign_sha256(tbs, n, d)
    return _pem(_seq(tbs, SIG_ALG, _bitstr(sig)), "CERTIFICATE"), ipb


# ---------- 缓存与对外接口 ----------
def _cache_dir(cache_dir=None):
    if cache_dir:
        d = Path(cache_dir)
    else:
        _pd = os.environ.get("MOXIANG_PORTABLE_DATA")
        if _pd:
            d = Path(_pd) / "墨香" / "tls"
        else:
            d = (Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming"))
                 / "墨香" / "tls")
    d.mkdir(parents=True, exist_ok=True)
    return d


def root_ca_path(cache_dir=None, key_pem=None):
    """返回（必要时生成）固定的本地根 CA 证书路径。"""
    d = _cache_dir(cache_dir)
    root = d / "root_ca.pem"
    if not root.is_file() or b"CERTIFICATE" not in root.read_bytes():
        key_pem = Path(key_pem) if key_pem else DEFAULT_KEY
        n, e, d2 = parse_private_key(key_pem)
        root.write_text(build_root_ca(n, e, d2), encoding="ascii")
    return root


def root_ca_der(cache_dir=None, key_pem=None):
    return _der_of_pem(root_ca_path(cache_dir, key_pem).read_text(encoding="ascii"))


def _chain_valid(path, ipb):
    """缓存链有效：含 leaf+root、leaf 的 SAN 含该 IP、未临近 398 天上限。"""
    try:
        txt = path.read_text(encoding="ascii")
        if txt.count("-----BEGIN CERTIFICATE-----") < 2:
            return False
        leaf = txt.split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----"
        der = _der_of_pem(leaf)
        if ipb not in der:
            return False
        # 390 天有效期，超过 300 天主动续期，保证永不超过 Apple 的 398 天限制
        age = datetime.datetime.now().timestamp() - path.stat().st_mtime
        return age < 300 * 86400
    except Exception:
        return False


def ensure_lan_cert(ip, cache_dir=None, key_pem=None):
    """确保存在对当前 IP 有效的「叶证书 + 根 CA」证书链，返回链文件路径。

    服务端用 load_cert_chain 加载本文件即可同时下发链；根 CA 固定不变，
    按 IP 缓存叶证书、重启稳定，Safari 信任一次后不再反复弹窗。
    """
    d = _cache_dir(cache_dir)
    root = root_ca_path(d, key_pem)
    chain = d / ("lan_%s.pem" % ip.replace(".", "_"))
    ipb = bytes(int(x) for x in ip.split("."))
    if _chain_valid(chain, ipb):
        return chain
    key_pem = Path(key_pem) if key_pem else DEFAULT_KEY
    n, e, dk = parse_private_key(key_pem)
    leaf, _ = build_cert(ip, n, e, dk, days=LEAF_DAYS)
    chain.write_text(leaf + root.read_text(encoding="ascii"), encoding="ascii")
    return chain


def mobileconfig(cache_dir=None, key_pem=None):
    """生成 iOS/iPadOS 配置描述文件：安装本地根证书（只需一次）。

    安装后须到「设置 → 通用 → 关于本机 → 证书信任设置」开启对该根的完全信任；
    这是 Apple 对自签根证书的系统级要求，任何本地 HTTPS 方案都绕不开。
    """
    der = root_ca_der(cache_dir, key_pem)
    uid = hashlib.sha1(der).hexdigest().upper()
    uuid = "%s-%s-%s-%s-%s" % (uid[:8], uid[8:12], uid[12:16], uid[16:20], uid[20:32])
    cert_uuid = "%s-%s-%s-%s-%s" % (uid[8:16], uid[16:20], uid[:8], uid[20:24], uid[24:36])
    payload = {
        "PayloadType": "Configuration",
        "PayloadVersion": 1,
        "PayloadIdentifier": PAYLOAD_ID,
        "PayloadUUID": uuid,
        "PayloadDisplayName": ROOT_CN,
        "PayloadDescription": "安装后请在 设置 → 通用 → 关于本机 → 证书信任设置 中开启完全信任，之后 Safari 不再提示非私人连接。",
        "PayloadContent": [{
            "PayloadType": "com.apple.security.root",
            "PayloadVersion": 1,
            "PayloadIdentifier": PAYLOAD_ID + ".cert",
            "PayloadUUID": cert_uuid,
            "PayloadDisplayName": ROOT_CN,
            "PayloadContent": der,
        }],
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=False)


if __name__ == "__main__":
    import sys
    ip = sys.argv[1] if len(sys.argv) > 1 else "192.168.31.249"
    n, e, d = parse_private_key(DEFAULT_KEY)
    print(build_cert(ip, n, e, d)[0])
