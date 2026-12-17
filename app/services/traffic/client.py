"""Cliente da API de integração do Sistema Divisão Tráfego (/api/v1).

A credencial (kind="traffic", provider="trafego") guarda {"base_url": endereço do painel, "api_key": "trf_..."}.
"""
import requests

TIMEOUT = 15


class TrafficError(RuntimeError):
    pass


class TrafficClient:
    def __init__(self, base_url: str, api_key: str):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        if not self.base_url.startswith(("http://", "https://")):
            raise TrafficError("Endereço do Tráfego inválido: use https://...")
        if not self.api_key:
            raise TrafficError("Chave de API do Tráfego não informada.")

    @classmethod
    def from_secret(cls, secret: dict) -> "TrafficClient":
        return cls(secret.get("base_url", ""), secret.get("api_key", ""))

    def _req(self, method: str, path: str, json=None) -> dict:
        try:
            r = requests.request(method, f"{self.base_url}/api/v1{path}", json=json, timeout=TIMEOUT,
                                 headers={"Authorization": f"Bearer {self.api_key}"})
        except requests.RequestException as exc:
            raise TrafficError(f"Não foi possível falar com o Tráfego: {exc}") from exc
        if r.status_code == 404 and method == "DELETE":
            return {}
        if not r.ok:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = r.text[:200]
            raise TrafficError(f"Tráfego respondeu {r.status_code}: {detail}")
        return r.json() if r.content else {}

    def me(self) -> dict:
        return self._req("GET", "/me")

    def upsert_campaign(self, external_ref: str, name: str, domain: str, enabled: bool = True) -> dict:
        """Cria/atualiza a campanha gate do deployment. Sempre devolve uma gate_key nova."""
        return self._req("POST", "/campaigns", {
            "external_ref": external_ref, "name": name, "domains": f"{domain},www.{domain}",
            "enabled": enabled, "source": "deployer", "rotate_key": True,
        })

    def set_enabled(self, campaign_id: int, enabled: bool) -> dict:
        return self._req("PATCH", f"/campaigns/{campaign_id}", {"enabled": enabled})

    def delete_campaign(self, campaign_id: int) -> None:
        self._req("DELETE", f"/campaigns/{campaign_id}")
