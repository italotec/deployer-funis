from functools import wraps

from flask import Blueprint, jsonify, request

from ..models import User, Vps, Domain, Deployment

bp = Blueprint("api", __name__, url_prefix="/api")


def require_api_key(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        key = request.headers.get("X-Api-Key") or request.args.get("api_key")
        user = User.query.filter_by(api_key=key).first() if key else None
        if not user:
            return jsonify({"error": "invalid api key"}), 401
        request.api_user = user
        return f(*args, **kwargs)
    return wrapper


@bp.route("/status")
@require_api_key
def status():
    user = request.api_user
    return jsonify({
        "vps_count": Vps.query.filter_by(user_id=user.id).count(),
        "domain_count": Domain.query.filter_by(user_id=user.id).count(),
        "deployments_live": Deployment.query.filter_by(user_id=user.id, status="live").count(),
    })


def _traffic_out(d):
    return {
        "deployment_id": d.id, "domain": d.domain.name if d.domain else None, "status": d.status,
        "traffic_enabled": d.traffic_enabled, "traffic_status": d.traffic_status or "off",
        "traffic_message": d.traffic_message, "traffic_panel_url": d.traffic_panel_url,
        "traffic_credential_id": d.traffic_credential_id,
    }


@bp.route("/deployments/<int:deployment_id>/traffic", methods=["GET", "POST"])
@require_api_key
def deployment_traffic(deployment_id):
    """GET: estado do roteamento. POST {"enabled": true|false, "credential_id": opcional}: liga/desliga."""
    from .deployments import set_traffic
    d = Deployment.query.filter_by(id=deployment_id, user_id=request.api_user.id).first()
    if not d:
        return jsonify({"error": "deployment not found"}), 404
    if request.method == "GET":
        return jsonify(_traffic_out(d))
    body = request.get_json(silent=True) or {}
    ok, msg = set_traffic(d, bool(body.get("enabled")), body.get("credential_id"))
    return jsonify({"ok": ok, "message": msg, **_traffic_out(d)}), (202 if ok else 409)


@bp.route("/vps")
@require_api_key
def list_vps():
    user = request.api_user
    vpses = Vps.query.filter_by(user_id=user.id).all()
    return jsonify([
        {
            "id": v.id,
            "label": v.label,
            "provider": v.provider,
            "ip_address": v.ip_address,
            "status": v.status,
            "deployment_count": v.deployment_count,
        }
        for v in vpses
    ])
