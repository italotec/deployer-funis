import hashlib
import os
import re
import shlex
from urllib.parse import urlsplit

import jinja2

from .ssh import get_ssh_session

_TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "nginx")
_env = jinja2.Environment(loader=jinja2.FileSystemLoader(_TEMPLATES_DIR))


_STACK_TEMPLATES = {
    "php": "php_site.conf.j2",
    "node": "node_site.conf.j2",
    "static": "site.conf.j2",
}


def render_site_conf(domain: str, webroot: str, stack: str, php_socket: str = "", app_port: int = 0) -> str:
    tpl = _env.get_template(_STACK_TEMPLATES.get(stack, "site.conf.j2"))
    return tpl.render(domain=domain, webroot=webroot, php_socket=php_socket, app_port=app_port)


def deploy_site_conf(vps, domain: str, conf_text: str, log=lambda msg: None) -> str:
    """Writes the nginx server block, enables it, tests, and reloads nginx. Returns the remote conf path."""
    session = get_ssh_session(vps)
    session.connect()
    try:
        available_path = f"/etc/nginx/sites-available/{domain}.conf"
        enabled_path = f"/etc/nginx/sites-enabled/{domain}.conf"
        backup_path = f"{available_path}.bak"
        # Guarda a versão anterior para restaurar se a nova não passar no `nginx -t` —
        # um conf inválido em sites-enabled bloqueia o reload de todos os sites da VPS.
        session.run(f"rm -f {backup_path}; if [ -f {available_path} ]; then cp {available_path} {backup_path}; fi")
        session.write_file(available_path, conf_text)
        session.run(f"ln -sf {available_path} {enabled_path}")
        log("Testando configuração do nginx...")
        try:
            session.run("nginx -t")
        except Exception:
            session.run(
                f"if [ -f {backup_path} ]; then mv -f {backup_path} {available_path}; "
                f"else rm -f {available_path} {enabled_path}; fi"
            )
            raise
        session.run(f"rm -f {backup_path}")
        session.run("systemctl reload nginx")
        return available_path
    finally:
        session.close()


def remove_site_conf(vps, domain: str, log=lambda msg: None):
    session = get_ssh_session(vps)
    session.connect()
    try:
        session.run(
            f"rm -f /etc/nginx/sites-available/{domain}.conf /etc/nginx/sites-enabled/{domain}.conf "
            f"{_gate_paths(domain)['snippet']} {_gate_paths(domain)['upstream']} {_gate_paths(domain)['upstream_link']}"
        )
        session.run("nginx -t && systemctl reload nginx || true")
    finally:
        session.close()


# ---------------- Sistema Divisão Tráfego (gate) ----------------
GATE_DIR = "/etc/nginx/trafego"


def _gate_paths(domain: str) -> dict:
    return {
        "snippet": f"{GATE_DIR}/{domain}.gate.conf",  # incluído dentro do server {} (ver templates)
        "upstream": f"{GATE_DIR}/{domain}.upstream.conf",  # nível http: precisa estar em sites-enabled
        "upstream_link": f"/etc/nginx/sites-enabled/zz-trafego-{domain}.conf",
        "site": f"/etc/nginx/sites-available/{domain}.conf",
    }


def render_gate_confs(domain: str, gate_url: str, gate_key: str) -> tuple[str, str]:
    """Devolve (snippet do server, upstream). gate_url: base da porta pública do Tráfego, ex.: https://gate.x.com"""
    u = urlsplit(gate_url)
    if u.scheme != "https" or not u.hostname:
        raise ValueError("O endereço público do Tráfego precisa ser https://...")
    if not re.fullmatch(r"trg_[A-Za-z0-9_-]{20,80}", gate_key or ""):
        raise ValueError("Chave de gate inválida.")
    upstream = "trf_" + hashlib.sha1(domain.encode()).hexdigest()[:12]
    ctx = {
        "domain": domain, "upstream": upstream, "gate_host": u.hostname, "gate_port": u.port or 443, "gate_key": gate_key,
        "connect_timeout": "300ms", "read_timeout": "500ms",
    }
    return _env.get_template("trafego_gate.conf.j2").render(**ctx), _env.get_template("trafego_upstream.conf.j2").render(**ctx)


def enable_gate(vps, domain: str, gate_url: str, gate_key: str, log=lambda msg: None):
    """Liga o roteamento: grava os confs do gate, garante o include no server block (sites antigos,
    já editados pelo certbot, não têm) e recarrega. Se o `nginx -t` falhar, desfaz tudo."""
    snippet, upstream = render_gate_confs(domain, gate_url, gate_key)
    p = _gate_paths(domain)
    include = f"include {GATE_DIR}/{domain}.gate*.conf;"
    session = get_ssh_session(vps)
    session.connect()
    try:
        session.run(f"mkdir -p {GATE_DIR} && chmod 700 {GATE_DIR}")
        site_bak = f"{p['site']}.trfbak"
        session.run(f"rm -f {site_bak}")
        has_include = session.run(f"grep -cF {shlex.quote(include)} {p['site']} || true").strip()
        if has_include in ("", "0"):
            log("Adicionando o include do gate ao site no nginx...")
            line = f"    {include}"
            session.run(
                f"cp {p['site']} {site_bak} && "
                f"sed -i {shlex.quote('/^[[:space:]]*server_name[[:space:]]/a\\' + line)} {p['site']}"
            )
        session.write_file(p["snippet"], snippet)
        session.write_file(p["upstream"], upstream)
        session.run(f"chmod 600 {p['snippet']} {p['upstream']} && ln -sf {p['upstream']} {p['upstream_link']}")
        log("Testando configuração do nginx...")
        try:
            session.run("nginx -t")
        except Exception:
            session.run(
                f"rm -f {p['snippet']} {p['upstream']} {p['upstream_link']}; "
                f"if [ -f {site_bak} ]; then mv -f {site_bak} {p['site']}; fi"
            )
            raise
        session.run(f"rm -f {site_bak}")
        session.run("systemctl reload nginx")
        log("Roteamento pelo Tráfego ativo.")
    finally:
        session.close()


def disable_gate(vps, domain: str, log=lambda msg: None):
    """Desliga o roteamento: remove os confs do gate (o include sem arquivo não faz nada) e recarrega."""
    p = _gate_paths(domain)
    session = get_ssh_session(vps)
    session.connect()
    try:
        session.run(f"rm -f {p['snippet']} {p['upstream']} {p['upstream_link']}")
        session.run("nginx -t && systemctl reload nginx")
        log("Roteamento pelo Tráfego desligado.")
    finally:
        session.close()
