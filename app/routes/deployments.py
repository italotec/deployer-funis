import os
import time

from flask import Blueprint, render_template, redirect, url_for, flash, request, current_app
from flask_login import login_required, current_user

from .. import db, jobs
from ..models import Deployment, ProviderCredential, User

bp = Blueprint("deployments", __name__, url_prefix="/deploys")

_TERMINAL_STATUSES = {"live", "error"}


@bp.route("/")
@login_required
def deployments_page():
    deployments = Deployment.query.filter_by(user_id=current_user.id).order_by(Deployment.created_at.desc()).all()
    return render_template("deployments.html", title="Deploys", deployments=deployments)


@bp.route("/<int:deployment_id>")
@login_required
def deployment_detail(deployment_id):
    dep = Deployment.query.filter_by(id=deployment_id, user_id=current_user.id).first_or_404()
    if not current_user.api_key:
        current_user.generate_api_key()
        db.session.commit()
    traffic_creds = ProviderCredential.query.filter_by(user_id=current_user.id, kind="traffic").order_by(ProviderCredential.label).all()
    return render_template("deployment_detail.html", title="Deploy", dep=dep, traffic_creds=traffic_creds)


def set_traffic(dep, enable: bool, credential_id=None) -> tuple[bool, str]:
    """Liga/desliga o roteamento pelo Sistema Divisão Tráfego. Usado pela tela e pela API."""
    if dep.traffic_status in ("enabling", "disabling"):
        return False, "Já existe uma operação de roteamento em andamento."
    if enable:
        if dep.status != "live":
            return False, "O deploy precisa estar no ar (live) para ligar o roteamento."
        cred_id = credential_id or dep.traffic_credential_id
        cred = ProviderCredential.query.filter_by(id=cred_id, user_id=dep.user_id, kind="traffic").first() if cred_id else None
        if not cred:
            return False, "Escolha uma credencial do Sistema Divisão Tráfego (cadastre em Credenciais)."
        dep.traffic_credential_id = cred.id
        dep.traffic_status = "enabling"
        dep.traffic_message = "Ligando..."
    else:
        if not dep.traffic_enabled and dep.traffic_status != "error":
            return False, "O roteamento já está desligado."
        dep.traffic_status = "disabling"
        dep.traffic_message = "Desligando..."
    db.session.commit()
    jobs.start_traffic_job(dep.id, enable)
    return True, "Ligando o roteamento..." if enable else "Desligando o roteamento..."


@bp.route("/<int:deployment_id>/trafego", methods=["POST"])
@login_required
def toggle_traffic(deployment_id):
    dep = Deployment.query.filter_by(id=deployment_id, user_id=current_user.id).first_or_404()
    ok, msg = set_traffic(dep, request.form.get("action") == "on", request.form.get("credential_id", type=int))
    flash(msg, "success" if ok else "error")
    return redirect(url_for("deployments.deployment_detail", deployment_id=dep.id))


@bp.route("/<int:deployment_id>/retry", methods=["POST"])
@login_required
def retry_deployment(deployment_id):
    dep = Deployment.query.filter_by(id=deployment_id, user_id=current_user.id).first_or_404()
    dep.status = "queued"
    dep.last_message = "Reenfileirado."
    db.session.commit()
    jobs.start_retry_deployment_job(dep.id)
    flash("Deploy reenviado.", "success")
    return redirect(url_for("deployments.deployment_detail", deployment_id=dep.id))


@bp.route("/<int:deployment_id>/remover", methods=["POST"])
@login_required
def teardown_deployment(deployment_id):
    dep = Deployment.query.filter_by(id=deployment_id, user_id=current_user.id).first_or_404()
    jobs.start_teardown_deployment_job(dep.id)
    flash("Removendo deploy...", "success")
    return redirect(url_for("deployments.deployments_page"))


# ── WebSocket: live deploy log tail (registered via sock.route in __init__.py) ──

def handle_deployment_ws(ws):
    token = request.args.get("token", "").strip()
    deployment_id = request.args.get("id", type=int)

    user = User.query.filter_by(api_key=token).first() if token else None
    dep = db.session.get(Deployment, deployment_id) if deployment_id else None
    valid = bool(user and dep and dep.user_id == user.id)
    db.session.remove()

    if not valid:
        ws.close()
        return

    log_path = os.path.join(current_app.config["DEPLOY_LOGS_DIR"], f"{deployment_id}.log")
    sent_bytes = 0

    while True:
        if os.path.exists(log_path):
            with open(log_path, "rb") as f:
                f.seek(sent_bytes)
                chunk = f.read()
            if chunk:
                sent_bytes += len(chunk)
                for line in chunk.decode("utf-8", errors="replace").splitlines():
                    try:
                        ws.send(line)
                    except Exception:
                        return

        dep = db.session.get(Deployment, deployment_id)
        status = dep.status if dep else "error"
        db.session.remove()

        if status in _TERMINAL_STATUSES:
            try:
                ws.send(f"__STATUS__:{status}")
            except Exception:
                pass
            break

        time.sleep(1)
