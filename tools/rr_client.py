# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Open25-DM32 Contributors
"""RadioReference Database Web Service (SOAP, api.radioreference.com/soap2) for the codeplug editor's download.

Each user signs in with their own RadioReference Premium account; the application key is the one RadioReference issued
for this program (or the user's own). Nothing is stored here: the editor keeps the user name and key in the console's
settings if asked, the password only for the session. Only HTTPS is used: a password is never sent in the clear.

What it fetches (on request, one system at a time): a trunked system's details, sites (control channels) and talk
groups with their categories. They are saved as the same CSV files RadioReference's own exports are
(data/trs_tg_<sid>.csv, data/trs_sites_<sid>.csv), for the user's own radio and console only.
"""
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

ENDPOINT = "https://api.radioreference.com/soap2/index.php"
NS = "http://api.radioreference.com/soap2"
API_VERSION = "15"      # authInfo.version (the API's version string; a setting where RadioReference asks for another)
USER_AGENT = "Open25Console"


class RRError(Exception):
    pass


def builtin_key():
    """The application key a release build carries (build_console_exe.py --rr-key-file), or '' """
    try:
        import rr_builtin as b
    except ImportError:
        return ""
    return bytes(x ^ y for x, y in zip(b.A, b.B)).decode()


def _value(v):
    if isinstance(v, bool):
        return "xsd:boolean", "true" if v else "false"
    if isinstance(v, int):
        return "xsd:int", str(v)
    return "xsd:string", escape(str(v))


def envelope(op, params, auth):
    """An rpc/encoded SOAP 1.1 request: op's params in order, then authInfo"""
    body = []
    for k, v in params:
        t, s = _value(v)
        body.append(f'<{k} xsi:type="{t}">{s}</{k}>')
    a = "".join(f'<{k} xsi:type="xsd:string">{escape(str(auth[k]))}</{k}>'
                for k in ("username", "password", "appKey", "version", "style"))
    body.append(f'<authInfo xsi:type="tns:authInfo">{a}</authInfo>')
    return ('<?xml version="1.0" encoding="UTF-8"?>'
            '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
            'xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
            f'xmlns:soapenc="http://schemas.xmlsoap.org/soap/encoding/" xmlns:tns="{NS}">'
            '<soapenv:Body>'
            f'<tns:{op} soapenv:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">{"".join(body)}</tns:{op}>'
            '</soapenv:Body></soapenv:Envelope>').encode("utf-8")


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def to_py(el):
    """A SOAP-encoded element as Python: text, a list (arrays: every child named alike, or "item"), or a dict"""
    kids = list(el)
    if not kids:
        return (el.text or "").strip()
    names = [_local(k.tag) for k in kids]
    if all(n == "item" for n in names) or (len(kids) > 1 and len(set(names)) == 1) or \
            "Array" in el.get("{http://www.w3.org/2001/XMLSchema-instance}type", ""):
        return [to_py(k) for k in kids]
    return {n: to_py(k) for n, k in zip(names, kids)}


class Client:
    def __init__(self, username, password, app_key, version=API_VERSION, endpoint=ENDPOINT, timeout=30):
        if not endpoint.lower().startswith("https://"):
            raise RRError("RadioReference: only HTTPS (the password would go in the clear)")
        self.auth = {"username": username, "password": password, "appKey": app_key, "version": version,
                     "style": "rpc"}
        self.endpoint, self.timeout = endpoint, timeout

    def call(self, op, *params):
        req = urllib.request.Request(self.endpoint, envelope(op, params, self.auth), method="POST", headers={
            "Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{NS}#{op}"', "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            data = e.read()             # a SOAP fault comes with HTTP 500
        except (urllib.error.URLError, OSError) as e:
            raise RRError(f"RadioReference: no connection ({e})")
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            raise RRError("RadioReference: the answer isn't SOAP: " + data[:200].decode("utf-8", "replace"))
        body = next((e for e in root.iter() if _local(e.tag) == "Body"), None)
        if body is None or not len(body):
            raise RRError("RadioReference: empty answer")
        first = body[0]
        if _local(first.tag) == "Fault":
            f = to_py(first)
            raise RRError("RadioReference: " + (f.get("faultstring") or str(f) if isinstance(f, dict) else str(f)))
        ret = list(first)
        return to_py(ret[0]) if len(ret) == 1 else to_py(first)

    # The operations used (RadioReference's WSDL names)
    def user(self):
        return self.call("getUserData")

    def system(self, sid):
        return self.call("getTrsDetails", ("sid", int(sid)))

    def sites(self, sid):
        return self.call("getTrsSites", ("sid", int(sid)))

    def talkgroups(self, sid):
        return self.call("getTrsTalkgroups", ("sid", int(sid)), ("tgCid", 0), ("tgTag", 0), ("tgDec", 0))

    def categories(self, sid):
        return self.call("getTrsTalkgroupCats", ("sid", int(sid)))


def _items(x):
    return x if isinstance(x, list) else [x] if isinstance(x, dict) else []


def _first(d, *keys, default=""):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d[k]
    return default


MODES = {"d": "D", "de": "DE", "e": "E", "t": "T", "te": "TE", "a": "A", "m": "M"}


def tg_rows(tgs, cats):
    """Talk groups as RadioReference's CSV export has them: Decimal, Hex, Alpha Tag, Mode, Description, Tag, Category"""
    cat = {str(_first(c, "tgCid", "id")): _first(c, "tgCname", "name") for c in _items(cats)}
    rows = []
    for t in _items(tgs):
        try:
            dec = int(_first(t, "tgDec", "dec"))
        except (TypeError, ValueError):
            continue
        mode = str(_first(t, "tgMode", "mode")).lower()
        enc = str(_first(t, "enc", default="0")) not in ("0", "", "false")
        m = MODES.get(mode, mode.upper()) or "D"
        if enc and "E" not in m:
            m += "E"
        tags = _first(t, "tags", default="")
        tag = ", ".join(str(_first(x, "tagDescr", "descr")) for x in _items(tags)) if not isinstance(tags, str) else tags
        rows.append({"Decimal": dec, "Hex": f"{dec:x}", "Alpha Tag": _first(t, "tgAlpha", "alpha"), "Mode": m,
                     "Description": _first(t, "tgDescr", "descr"), "Tag": tag,
                     "Category": cat.get(str(_first(t, "tgCid", "cid")), "")})
    return rows


def site_rows(sites):
    """Sites as the export has them, with the control channel frequencies (MHz, comma separated)"""
    rows = []
    for s in _items(sites):
        freqs = []
        for f in _items(_first(s, "siteFreqs", "freqs", default=[])):
            mhz = _first(f, "freq", default="")
            if mhz:
                freqs.append(f"{float(mhz):.5f}")
        rows.append({"RFSS": _first(s, "rfss"), "Site Dec": _first(s, "siteNumber", "siteId"),
                     "Description": _first(s, "siteDescr", "descr"), "County Name": _first(s, "siteCt", "county"),
                     "Lat": _first(s, "lat"), "Lon": _first(s, "lon"), "Frequencies": ",".join(freqs)})
    return rows


def _hex(v):
    try:
        return int(str(v).strip(), 16)
    except (TypeError, ValueError):
        return None


def system_info(details):
    """getTrsDetails as (name, [(wacn, sysid), ...]): the P25 identities (hex strings in RadioReference), [] if none"""
    ids = []
    for s in _items(_first(details, "sysid", default=[])):
        wacn, sysid = _hex(_first(s, "wacn")), _hex(_first(s, "sysid"))
        if wacn is not None and sysid is not None and 0 <= wacn <= 0xFFFFF and 0 < sysid <= 0xFFF and \
                (wacn, sysid) not in ids:
            ids.append((wacn, sysid))
    return str(_first(details, "sName", "name")).strip(), ids


CONTROL_USES = ("c", "a", "d")      # RadioReference's frequency use: control, alternate control, data


def control_freqs(sites):
    """The control channel frequencies (Hz) of getTrsSites, site by site in RadioReference's order; a site without
    use flags gives all of its frequencies"""
    out = []
    for s in _items(sites):
        freqs = [f for f in _items(_first(s, "siteFreqs", "freqs", default=[])) if _first(f, "freq", default="")]
        cc = [f for f in freqs if str(_first(f, "use", default="")).strip().lower() in CONTROL_USES]
        for f in cc or freqs:
            try:
                hz = int(round(float(_first(f, "freq")) * 1e6))
            except (TypeError, ValueError):
                continue
            if hz > 0 and hz not in out:
                out.append(hz)
    return out


def save_csv(path, rows, fields):
    import csv
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


TG_FIELDS = ["Decimal", "Hex", "Alpha Tag", "Mode", "Description", "Tag", "Category"]
SITE_FIELDS = ["RFSS", "Site Dec", "Description", "County Name", "Lat", "Lon", "Frequencies"]
