"""Vue Streamlit intégrée : Assistant local RGPD pour piloter cli_suivi.py en langage naturel."""

from __future__ import annotations

import json
import mimetypes
import queue
import threading
import time
from pathlib import Path
from typing import Any

import requests
import streamlit as st
from streamlit import session_state as ss

from config import DEMO_MODE
from gemini_secret import (
    gemini_api_key_exists,
    load_gemini_api_key,
    save_gemini_api_key,
)
from local_llm_client import (
    DEFAULT_LMSTUDIO_URL,
    DEFAULT_OLLAMA_URL,
    GEMINI_API_BASE_URL,
    ConversationStore,
    check_backend_health,
    run_agent_turn,
    validate_localhost_url,
)
from mcp_suivi_av_per import build_mcp_client_config
from suivi_local_tools import execute_tool, is_write_action

_QUICK_PROMPTS: list[tuple[str, str]] = [
    ("👥 Clients & contrats", "Liste les clients et leurs contrats AV/PER disponibles."),
    ("📋 Listes de fonds types", "Affiche nos listes de fonds types enregistrées."),
    ("🔎 Rechercher Carmignac", "Recherche les fonds contenant 'Carmignac' dans le catalogue local."),
    ("📊 Synthèse 1er client", "Trouve le premier client de la liste puis fais la synthèse de son contrat avec graphiques."),
]


def _get_store() -> ConversationStore:
    store = ss.get("_assistant_store")
    if not isinstance(store, ConversationStore):
        store = ConversationStore()
        ss["_assistant_store"] = store
    return store


def _init_state(store: ConversationStore) -> None:
    ss.setdefault("_assistant_backend", "ollama")
    ss.setdefault("_assistant_ollama_url", DEFAULT_OLLAMA_URL)
    ss.setdefault("_assistant_lmstudio_url", DEFAULT_LMSTUDIO_URL)
    ss.setdefault("_assistant_num_ctx", 16384)
    ss.setdefault("_assistant_disable_thinking", True)
    ss.setdefault("_assistant_demo_mode", bool(DEMO_MODE))
    ss.setdefault("_assistant_anonymize", False)
    ss.setdefault("_assistant_model", "")
    ss.setdefault("_assistant_health", None)
    ss.setdefault("_assistant_pending_prompt", None)

    if "_assistant_active_conv" not in ss or not ss["_assistant_active_conv"]:
        convs = store.list_conversations(limit=1)
        ss["_assistant_active_conv"] = convs[0]["id"] if convs else None


def _current_base_url() -> str:
    backend = ss["_assistant_backend"]
    if backend == "gemini_hybrid":
        return GEMINI_API_BASE_URL
    return ss["_assistant_ollama_url"] if backend == "ollama" else ss["_assistant_lmstudio_url"]


def _refresh_health(force: bool = False) -> dict[str, Any]:
    backend = ss["_assistant_backend"]
    base_url = _current_base_url()
    cache_key = f"{backend}|{base_url}"
    cached = ss.get("_assistant_health")
    if not force and isinstance(cached, dict) and cached.get("_key") == cache_key:
        return cached
    info = check_backend_health(backend, base_url, timeout=2)
    info["_key"] = cache_key
    ss["_assistant_health"] = info
    if info["ok"] and info["models"]:
        if ss.get("_assistant_model") not in info["models"]:
            ss["_assistant_model"] = info["recommended"]
    return info


def _auto_title(text: str) -> str:
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return "Nouvelle conversation"
    return clean if len(clean) <= 58 else clean[:55].rstrip() + "…"


def _format_short_ts(iso_ts: str) -> str:
    if not iso_ts:
        return ""
    return iso_ts.replace("T", " ")[:16]


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pptx":
        return "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    if ext == ".pdf":
        return "application/pdf"
    if ext == ".zip":
        return "application/zip"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _render_privacy_report(privacy_report: dict[str, Any] | None) -> None:
    if not isinstance(privacy_report, dict):
        return
    total = int(privacy_report.get("total_replacements") or 0)
    with st.expander(
        f"🛡️ Audit Sas RGPD — texte pseudonymisé envoyé à Gemini ({total} masquage(s))",
        expanded=False,
    ):
        c1, c2, c3 = st.columns(3)
        c1.metric("Clients masqués", int(privacy_report.get("clients_masked") or 0))
        c2.metric("Contrats masqués", int(privacy_report.get("contracts_masked") or 0))
        c3.metric("Motifs (email/tél/IBAN/NIR)", int(privacy_report.get("patterns_masked") or 0))
        v_cli = int(privacy_report.get("vault_clients_count") or 0)
        v_ctr = int(privacy_report.get("vault_contracts_count") or 0)
        st.caption(
            f"Coffre local actif : **{v_cli}** client(s), **{v_ctr}** contrat(s). "
            "Les noms réels ci-dessous ne quittent jamais ce Mac."
        )
        if privacy_report.get("skill_loaded"):
            st.caption("📘 Guide métier `suivi-av-per` (`SKILL.md`) chargé dynamiquement.")
        anon_prompt = str(privacy_report.get("anonymized_prompt") or "")
        if anon_prompt:
            st.markdown("**Prompt utilisateur réellement transmis à Gemini :**")
            st.code(anon_prompt, language="text")


def _render_tool_events(tool_events: list[dict[str, Any]]) -> None:
    if not tool_events:
        return
    with st.expander(f"🛠️ Exécutions CLI ({len(tool_events)})", expanded=False):
        for idx, ev in enumerate(tool_events, start=1):
            status = ev.get("status", "")
            icon = (
                "✅"
                if status == "ok"
                else ("⚠️" if status in {"confirmation_required", "otp_required"} else "❌")
            )
            dur = ev.get("duration_s", 0.0)
            st.markdown(
                f"**{idx}. {icon} `{ev.get('tool_name', '')}`** — statut : `{status}` · `{dur:.2f}s`"
            )
            cli_prev = ev.get("cli_preview") or ""
            if cli_prev:
                st.code(cli_prev, language="bash")
            if ev.get("message") and status != "ok":
                st.caption(str(ev["message"]))


def _render_charts(charts: dict[str, str]) -> None:
    existing = [(lbl, Path(p)) for lbl, p in (charts or {}).items() if p and Path(p).is_file()]
    if not existing:
        return
    cols = st.columns(2)
    for idx, (label, img_path) in enumerate(existing):
        with cols[idx % 2]:
            st.image(str(img_path), caption=label, use_container_width=True)


def _render_artifacts(artifacts: list[str], msg_id: int) -> None:
    existing = [Path(p) for p in (artifacts or []) if p and Path(p).is_file()]
    if not existing:
        return
    st.markdown("**📎 Fichiers générés**")
    for idx, path in enumerate(existing):
        c1, c2 = st.columns([0.65, 0.35])
        with c1:
            st.caption(f"`{path}`")
        with c2:
            try:
                data = path.read_bytes()
                st.download_button(
                    label=f"⬇️ {path.name}",
                    data=data,
                    file_name=path.name,
                    mime=_guess_mime(path),
                    key=f"dl_{msg_id}_{idx}_{path.name}",
                    use_container_width=True,
                )
            except OSError as exc:
                st.caption(f"Lecture impossible : {exc}")


def _handle_confirm_action(store: ConversationStore, conv_id: str, msg: dict[str, Any]) -> None:
    pending = msg.get("pending_action") or {}
    exec_args = dict(pending.get("exec_arguments") or {})
    tool_name = str(pending.get("tool_name") or "")
    demo_mode = bool(ss["_assistant_demo_mode"])
    # En mode hybride, l'exécution confirmée reste 100 % locale sans appel Gemini :
    # on désactive la pseudonymisation de sortie pour afficher et télécharger les fichiers en clair.
    anonymize = False if ss["_assistant_backend"] == "gemini_hybrid" else bool(ss["_assistant_anonymize"])

    with st.spinner(f"Exécution confirmée de `{tool_name}`..."):
        result = execute_tool(
            tool_name,
            exec_args,
            demo_mode=demo_mode,
            anonymize=anonymize,
            allow_write=True,
            conversation_id=conv_id,
        )

    store.log_audit(conv_id, tool_name, result.get("cli_preview", ""), True, result.get("status", "error"))
    updated_pending = {**pending, "resolved": True, "resolution": "confirmed"}
    store.update_message_pending_status(msg["id"], pending_action=updated_pending)

    ev = {
        "tool_name": tool_name,
        "arguments": pending.get("arguments") or {},
        "cli_preview": result.get("cli_preview", ""),
        "status": result.get("status", "error"),
        "duration_s": result.get("duration_s", 0.0),
        "message": result.get("message", ""),
    }

    otp_req = None
    if result.get("otp_required"):
        raw_res = result.get("raw_result") or {}
        otp_req = {
            "resolved": False,
            "tool_name": tool_name,
            "exec_arguments": {k: v for k, v in exec_args.items() if k != "otp"},
            "allow_write": True,
            "contact": str(raw_res.get("contact") or ""),
            "type_contact": str(raw_res.get("type_contact") or ""),
            "message": result.get("message", "Code de sécurité 2FA APICIL requis."),
        }
        reply_text = f"🔐 Code 2FA APICIL requis pour finaliser l'action confirmée `{tool_name}`."
    elif result.get("status") == "ok":
        reply_text = (
            f"✅ Action confirmée et exécutée : **{pending.get('reason') or tool_name}**.\n\n"
            f"```json\n{result['llm_summary'][:3500]}\n```"
        )
    else:
        reply_text = (
            f"❌ Échec lors de l'exécution confirmée de `{tool_name}` : "
            f"{result.get('message') or result.get('status')}"
        )

    store.add_message(
        conv_id,
        "assistant",
        reply_text,
        tool_events=[ev],
        charts=result.get("charts") or {},
        artifacts=result.get("artifacts") or [],
        otp_request=otp_req,
    )
    st.rerun()


def _handle_cancel_action(store: ConversationStore, conv_id: str, msg: dict[str, Any]) -> None:
    pending = msg.get("pending_action") or {}
    updated_pending = {**pending, "resolved": True, "resolution": "cancelled"}
    store.update_message_pending_status(msg["id"], pending_action=updated_pending)
    store.log_audit(conv_id, str(pending.get("tool_name") or ""), str(pending.get("cli_preview") or ""), False, "cancelled")
    store.add_message(
        conv_id,
        "assistant",
        f"🚫 Action annulée : **{pending.get('reason') or pending.get('tool_name', '')}**. Aucune modification n'a été effectuée.",
    )
    st.rerun()


def _handle_otp_submit(store: ConversationStore, conv_id: str, msg: dict[str, Any], otp_code: str) -> None:
    otp_req = msg.get("otp_request") or {}
    tool_name = str(otp_req.get("tool_name") or "")
    exec_args = {k: v for k, v in (otp_req.get("exec_arguments") or {}).items() if k != "otp"}
    allow_write = bool(otp_req.get("allow_write", False))
    exec_args["otp"] = otp_code.strip()

    with st.spinner("Vérification du code OTP APICIL et relance..."):
        anonymize_otp = False if ss["_assistant_backend"] == "gemini_hybrid" else bool(ss["_assistant_anonymize"])
        result = execute_tool(
            tool_name,
            exec_args,
            demo_mode=bool(ss["_assistant_demo_mode"]),
            anonymize=anonymize_otp,
            allow_write=allow_write,
            conversation_id=conv_id,
        )

    store.log_audit(
        conv_id,
        tool_name,
        result.get("cli_preview", ""),
        allow_write,
        result.get("status", "error"),
    )

    ev = {
        "tool_name": tool_name,
        "arguments": {k: ("******" if k == "otp" else v) for k, v in exec_args.items()},
        "cli_preview": result.get("cli_preview", ""),
        "status": result.get("status", "error"),
        "duration_s": result.get("duration_s", 0.0),
        "message": result.get("message", ""),
    }

    if result.get("otp_required"):
        st.error(result.get("message") or "Code OTP invalide ou expiré. Merci de réessayer.")
        return

    store.update_message_pending_status(msg["id"], otp_request={**otp_req, "resolved": True})

    if result.get("requires_confirmation"):
        pending_action = {
            "resolved": False,
            "resolution": "",
            "tool_name": tool_name,
            "arguments": {k: ("******" if k == "otp" else v) for k, v in exec_args.items()},
            "exec_arguments": result.get("raw_arguments_for_confirm") or exec_args,
            "reason": result.get("reason", ""),
            "cli_preview": result.get("cli_preview", ""),
        }
        reply_text = f"🔐 Code OTP accepté. Une confirmation humaine reste requise pour `{tool_name}`."
        store.add_message(conv_id, "assistant", reply_text, tool_events=[ev], pending_action=pending_action)
    elif result.get("status") == "ok":
        reply_text = (
            f"✅ Authentification APICIL réussie (`{tool_name}`).\n\n"
            f"```json\n{result['llm_summary'][:3500]}\n```"
        )
        store.add_message(
            conv_id,
            "assistant",
            reply_text,
            tool_events=[ev],
            charts=result.get("charts") or {},
            artifacts=result.get("artifacts") or [],
        )
    else:
        reply_text = f"❌ Erreur après saisie OTP (`{tool_name}`) : {result.get('message') or result.get('status')}"
        store.add_message(conv_id, "assistant", reply_text, tool_events=[ev])

    st.rerun()


def _render_pending_and_otp(store: ConversationStore, conv_id: str, msg: dict[str, Any]) -> None:
    pending = msg.get("pending_action")
    if isinstance(pending, dict):
        if pending.get("resolved"):
            res_lbl = "Confirmée et exécutée" if pending.get("resolution") == "confirmed" else "Annulée"
            st.caption(f"Action `{pending.get('tool_name', '')}` — {res_lbl}.")
        else:
            st.warning(
                f"**Validation humaine requise** : {pending.get('reason') or pending.get('tool_name', '')}\n\n"
                "Vérifiez la commande exacte ci-dessous avant d'exécuter :"
            )
            st.code(pending.get("cli_preview", ""), language="bash")
            b1, b2 = st.columns(2)
            with b1:
                if st.button(
                    "✅ Confirmer et exécuter",
                    key=f"confirm_{msg['id']}",
                    type="primary",
                    use_container_width=True,
                ):
                    _handle_confirm_action(store, conv_id, msg)
            with b2:
                if st.button(
                    "❌ Annuler",
                    key=f"cancel_{msg['id']}",
                    use_container_width=True,
                ):
                    _handle_cancel_action(store, conv_id, msg)

    otp_req = msg.get("otp_request")
    if isinstance(otp_req, dict):
        if otp_req.get("resolved"):
            st.caption("Code OTP APICIL validé.")
        else:
            contact = otp_req.get("contact") or ""
            detail = f" (envoyé à {contact})" if contact else ""
            st.info(
                f"🔐 **Code de sécurité 2FA APICIL requis**{detail}. "
                "Le code saisi n'est jamais enregistré dans l'historique ni dans le journal d'audit."
            )
            otp_val = st.text_input(
                "Code OTP APICIL",
                type="password",
                key=f"otp_input_{msg['id']}",
                placeholder="Ex: 123456",
            )
            if st.button(
                "🔐 Valider le code OTP et relancer",
                key=f"otp_submit_{msg['id']}",
                type="primary",
                disabled=not bool((otp_val or "").strip()),
            ):
                _handle_otp_submit(store, conv_id, msg, otp_val)


def _process_user_prompt(
    store: ConversationStore,
    health: dict[str, Any],
    prompt_text: str,
    chat_container: Any,
) -> None:
    text = (prompt_text or "").strip()
    if not text:
        return

    conv_id = ss.get("_assistant_active_conv")
    if not conv_id or store.get_conversation(conv_id) is None:
        conv_id = store.create_conversation(
            title=_auto_title(text),
            backend=ss["_assistant_backend"],
            model=ss.get("_assistant_model") or "",
            demo_mode=bool(ss["_assistant_demo_mode"]),
        )
        ss["_assistant_active_conv"] = conv_id
    else:
        existing_msgs = store.get_messages(conv_id)
        if not existing_msgs:
            store.rename_conversation(conv_id, _auto_title(text))

    history_before = store.get_messages(conv_id)
    store.add_message(conv_id, "user", text)

    backend = ss["_assistant_backend"]
    is_hybrid = backend == "gemini_hybrid"
    base_url = _current_base_url()
    if not is_hybrid:
        try:
            validate_localhost_url(base_url)
        except ValueError as exc:
            store.add_message(conv_id, "assistant", f"🛑 {exc}")
            st.rerun()
            return

    model = ss.get("_assistant_model") or ""
    if not health.get("ok") or not model:
        if is_hybrid:
            err_health = (
                "🔴 API Gemini non prête ou aucun modèle sélectionné. "
                "Renseignez votre clé API Gemini dans **⚙️ Moteur & RGPD**, "
                "puis cliquez sur **🔄 Rafraîchir les modèles**."
            )
        else:
            err_health = (
                "🔴 Aucun moteur LLM local joignable ou aucun modèle sélectionné. "
                "Démarrez **Ollama** (`ollama serve` + `ollama pull qwen3.5:9b`) ou **LM Studio**, "
                "puis cliquez sur **🔄 Rafraîchir les modèles**."
            )
        store.add_message(conv_id, "assistant", err_health)
        st.rerun()
        return

    demo_mode = bool(ss["_assistant_demo_mode"])
    anonymize = True if is_hybrid else bool(ss["_assistant_anonymize"])
    num_ctx = int(ss["_assistant_num_ctx"])
    disable_thinking = bool(ss["_assistant_disable_thinking"])

    ev_queue: queue.Queue[dict[str, Any]] = queue.Queue()

    def _worker() -> None:
        try:
            turn_res = run_agent_turn(
                backend=backend,
                base_url=base_url,
                model=model,
                history_messages=history_before,
                user_text=text,
                demo_mode=demo_mode,
                anonymize=anonymize,
                conversation_id=conv_id,
                num_ctx=num_ctx,
                disable_thinking=disable_thinking,
                stream=True,
                on_event=ev_queue.put,
            )
            ev_queue.put({"type": "__done__", "turn": turn_res})
        except ValueError as exc:
            ev_queue.put({"type": "__error__", "kind": "rgpd", "error": str(exc)})
        except requests.RequestException as exc:
            ev_queue.put({"type": "__error__", "kind": "network", "error": str(exc)})
        except Exception as exc:
            ev_queue.put({"type": "__error__", "kind": "unexpected", "error": f"{type(exc).__name__}: {exc}"})

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()

    turn: dict[str, Any] | None = None
    turn_t0 = time.monotonic()
    last_label_sec = -1

    phase = "llm_wait"
    current_step = 1
    thinking_buf = ""
    thinking_chars = 0
    streamed_text = ""
    streamed_step = 0
    active_tool_name = ""
    active_tool_preview = ""
    live_tok_per_s = 0.0
    last_tok_render = 0.0

    def _phase_label(elapsed: float) -> str:
        if phase == "tool":
            return f"⚙️ Étape {current_step} — Exécution CLI : {active_tool_name} ({elapsed:.1f}s)…"
        if phase == "thinking":
            prefix = "💭 Étape" if not is_hybrid else "💭 Étape"
            return f"{prefix} {current_step} — Raisonnement ({thinking_chars} car., {elapsed:.1f}s)…"
        if phase == "generating":
            spd = f" · {live_tok_per_s:.1f} tok/s" if live_tok_per_s > 0 else ""
            return f"✍️ Étape {current_step} — Génération de la réponse{spd} ({elapsed:.1f}s)…"
        if is_hybrid:
            return f"⚡ Étape {current_step} — Appel API Gemini (données pseudonymisées) ({elapsed:.1f}s)…"
        return f"🧠 Étape {current_step} — Analyse locale / chargement modèle ({elapsed:.1f}s)…"

    def _render_live_phase(placeholder: Any, elapsed: float) -> None:
        if phase == "tool":
            body = f"⏳ Exécution de **`{active_tool_name}`** ({elapsed:.1f}s)…"
            if active_tool_preview:
                body += f"\n```bash\n{active_tool_preview}\n```"
            placeholder.markdown(body)
        elif phase == "thinking":
            excerpt = " ".join(thinking_buf.split())[-140:]
            body = f"💭 Raisonnement en cours (**{thinking_chars}** car., {elapsed:.1f}s)…"
            if excerpt:
                body += f"\n> _{excerpt}_"
            placeholder.markdown(body)
        elif phase == "generating":
            spd = f" · **{live_tok_per_s:.1f} tok/s**" if live_tok_per_s > 0 else ""
            placeholder.markdown(f"✍️ Génération en cours ({len(streamed_text)} car., {elapsed:.1f}s){spd}…")
        elif is_hybrid:
            placeholder.markdown(f"⚡ Appel API Gemini `{model}` (texte pseudonymisé par le sas RGPD)… ({elapsed:.1f}s)")
        else:
            placeholder.markdown(f"⏳ Lecture du contexte / chargement `{model}` sur M1… ({elapsed:.1f}s)")

    with chat_container:
        with st.chat_message("user"):
            st.markdown(text)

        with st.chat_message("assistant"):
            init_label = (
                f"🛡️ Préparation du sas RGPD local → Gemini ({model})…"
                if is_hybrid
                else f"🧠 Étape 1 — Préparation du modèle local ({model})…"
            )
            status_box = st.status(init_label, expanded=True)
            with status_box:
                history_log = st.container()
                live_phase = st.empty()
            stream_placeholder = st.empty()

            _render_live_phase(live_phase, 0.0)

            while True:
                try:
                    item = ev_queue.get(timeout=0.25)
                except queue.Empty:
                    elapsed = time.monotonic() - turn_t0
                    _render_live_phase(live_phase, elapsed)
                    if int(elapsed) != last_label_sec:
                        last_label_sec = int(elapsed)
                        status_box.update(label=_phase_label(elapsed), state="running", expanded=True)
                    continue

                ev_type = item.get("type")
                elapsed = time.monotonic() - turn_t0

                if ev_type == "privacy_ready":
                    rep = item.get("report") or {}
                    with history_log:
                        st.markdown(
                            f"🛡️ Sas RGPD local : **{int(rep.get('total_replacements') or 0)}** masquage(s) "
                            f"(clients : {int(rep.get('clients_masked') or 0)}, "
                            f"contrats : {int(rep.get('contracts_masked') or 0)}, "
                            f"motifs : {int(rep.get('patterns_masked') or 0)})"
                        )

                elif ev_type == "llm_start":
                    current_step = int(item.get("step") or 1)
                    phase = "llm_wait"
                    thinking_buf = ""
                    thinking_chars = 0
                    active_tool_name = ""
                    active_tool_preview = ""
                    last_label_sec = int(elapsed)
                    status_box.update(label=_phase_label(elapsed), state="running", expanded=True)
                    _render_live_phase(live_phase, elapsed)

                elif ev_type == "thinking_delta":
                    phase = "thinking"
                    thinking_buf = (thinking_buf + str(item.get("delta") or ""))[-400:]
                    thinking_chars = int(item.get("total_chars") or len(thinking_buf))
                    if int(elapsed) != last_label_sec:
                        last_label_sec = int(elapsed)
                        status_box.update(label=_phase_label(elapsed), state="running", expanded=True)
                    _render_live_phase(live_phase, elapsed)

                elif ev_type == "content_delta":
                    step_num = int(item.get("step") or current_step)
                    if step_num != streamed_step:
                        streamed_step = step_num
                        streamed_text = ""
                    phase = "generating"
                    streamed_text += str(item.get("delta") or "")
                    now_m = time.monotonic()
                    if now_m - last_tok_render >= 0.05:
                        last_tok_render = now_m
                        stream_placeholder.markdown(streamed_text + " ▌")
                        _render_live_phase(live_phase, elapsed)

                elif ev_type == "llm_done":
                    live_tok_per_s = float(item.get("tok_per_s") or live_tok_per_s)
                    s_el = float(item.get("elapsed_s") or 0.0)
                    s_tok = int(item.get("eval_tokens") or 0)
                    s_calls = int(item.get("tool_calls_count") or 0)
                    spd_txt = f" · {item['tok_per_s']:.1f} tok/s" if float(item.get("tok_per_s") or 0.0) > 0 else ""
                    detail = f" · {s_calls} outil(s) demandé(s)" if s_calls > 0 else ""
                    tok_txt = f" · {s_tok} tok" if s_tok > 0 else ""
                    with history_log:
                        st.markdown(f"🧠 Étape {item.get('step', current_step)} terminée ({s_el:.2f}s{tok_txt}{spd_txt}{detail})")
                    if streamed_text:
                        stream_placeholder.markdown(streamed_text)

                elif ev_type == "tool_start":
                    phase = "tool"
                    active_tool_name = str(item.get("tool_name") or "")
                    active_tool_preview = str(item.get("cli_preview") or "")
                    last_label_sec = int(elapsed)
                    status_box.update(label=_phase_label(elapsed), state="running", expanded=True)
                    _render_live_phase(live_phase, elapsed)

                elif ev_type == "tool_done":
                    ev = item.get("event") or {}
                    t_status = ev.get("status", "error")
                    icon = (
                        "✅"
                        if t_status == "ok"
                        else ("⚠️" if t_status in {"confirmation_required", "otp_required"} else "❌")
                    )
                    store.log_audit(
                        conv_id,
                        str(ev.get("tool_name") or ""),
                        str(ev.get("cli_preview") or ""),
                        False,
                        t_status,
                    )
                    with history_log:
                        line = f"{icon} `{ev.get('tool_name', '')}` — `{t_status}` ({float(ev.get('duration_s') or 0.0):.2f}s)"
                        st.markdown(line)
                        if ev.get("cli_preview"):
                            st.caption(f"`{ev['cli_preview']}`")
                    active_tool_name = ""
                    active_tool_preview = ""

                elif ev_type == "__done__":
                    turn = item["turn"]
                    live_phase.empty()
                    if turn.get("content"):
                        stream_placeholder.markdown(turn["content"])
                    else:
                        stream_placeholder.empty()
                    metrics = turn.get("metrics") or {}
                    tot_s = float(metrics.get("total_elapsed_s") or (time.monotonic() - turn_t0))
                    tok_s = float(metrics.get("tok_per_s") or 0.0)
                    nb_tools = len(turn.get("tool_events") or [])
                    parts = [f"✅ Terminé en {tot_s:.1f}s"]
                    if nb_tools > 0:
                        parts.append(f"{nb_tools} outil(s) CLI")
                    if tok_s > 0:
                        parts.append(f"{tok_s:.1f} tok/s")
                    status_box.update(
                        label=" · ".join(parts),
                        state="complete",
                        expanded=False,
                    )
                    break

                elif ev_type == "__error__":
                    live_phase.empty()
                    kind = item.get("kind")
                    err_msg = item.get("error") or ""
                    if kind == "rgpd":
                        status_box.update(label="🛑 Bloqué (RGPD)", state="error", expanded=True)
                        content_err = f"🛑 {err_msg}"
                    elif kind == "network":
                        if is_hybrid:
                            status_box.update(label="🔴 Erreur API Gemini", state="error", expanded=True)
                            content_err = (
                                f"🔴 Impossible de communiquer avec l'API Gemini : `{err_msg}`.\n\n"
                                "Vérifiez votre clé API Gemini, votre connexion réseau et le modèle sélectionné."
                            )
                        else:
                            status_box.update(label="🔴 Erreur moteur local", state="error", expanded=True)
                            content_err = (
                                f"🔴 Impossible de communiquer avec le moteur local `{base_url}` : `{err_msg}`.\n\n"
                                "Vérifiez qu'Ollama ou LM Studio est lancé et que le modèle sélectionné est chargé."
                            )
                    else:
                        status_box.update(label="❌ Erreur inattendue", state="error", expanded=True)
                        content_err = f"❌ Erreur inattendue : `{err_msg}`"
                    turn = {
                        "content": content_err,
                        "tool_events": [],
                        "charts": {},
                        "artifacts": [],
                        "pending_action": None,
                        "otp_request": None,
                        "privacy_report": None,
                    }
                    stream_placeholder.markdown(content_err)
                    break

    if turn is not None:
        store.add_message(
            conv_id,
            "assistant",
            turn["content"] or "_(Aucune réponse textuelle retournée par le modèle.)_",
            tool_events=turn["tool_events"],
            charts=turn["charts"],
            artifacts=turn["artifacts"],
            pending_action=turn["pending_action"],
            otp_request=turn["otp_request"],
            privacy_report=turn.get("privacy_report"),
        )
    st.rerun()


def render_page() -> None:
    store = _get_store()
    _init_state(store)
    health = _refresh_health(force=False)

    # ------------------------------------------------------------------
    # Bandeau supérieur RGPD & état du moteur
    # ------------------------------------------------------------------
    st.title("🤖 Assistant IA Suivi AV/PER")
    is_hybrid = ss["_assistant_backend"] == "gemini_hybrid"
    if is_hybrid:
        st.warning(
            "🛡️ **Mode Hybride (Sas RGPD local → API Gemini)** : noms clients, numéros de contrat, "
            "emails, téléphones, IBAN et NIR sont remplacés **localement** par `CLIENT_NNN` / `CTR_NNN` "
            "avant envoi à `generativelanguage.googleapis.com`. "
            "Les bilans PPTX et Fiches Conseil PDF **nominatifs** restent générés 100 % localement sur ce Mac."
        )
        if health.get("ok"):
            active_model = ss.get("_assistant_model") or "(aucun modèle)"
            st.success(f"🟢 **API Gemini connectée (via Sas RGPD local)** · Modèle actif : **`{active_model}`**")
        else:
            st.error(f"🔴 **API Gemini non prête** ({health.get('error') or 'non joignable'})")
    else:
        st.info(
            "🔒 **100 % Local (`127.0.0.1`) — Conformité RGPD** : aucune donnée client ne quitte ce Mac vers un cloud IA. "
            "Historique stocké uniquement en local (`~/.01_suivi_av_per/assistant_conversations.db`)."
        )

        backend_lbl = "Ollama" if ss["_assistant_backend"] == "ollama" else "LM Studio"
        if health.get("ok"):
            active_model = ss.get("_assistant_model") or "(aucun modèle)"
            st.success(f"🟢 **{backend_lbl} connecté** sur `{_current_base_url()}` · Modèle actif : **`{active_model}`**")
        else:
            st.error(f"🔴 **Aucun moteur LLM local détecté** ({health.get('error') or 'non joignable'})")
            with st.expander("📖 Démarrer votre moteur LLM local sur MacBook Pro M1 16 Go", expanded=False):
                st.markdown(
                    "**Option A — Ollama (natif Apple Silicon / Metal, recommandé)** :\n"
                    "```bash\n"
                    "/opt/homebrew/bin/brew install ollama\n"
                    "ollama serve\n"
                    "ollama pull qwen3.5:9b   # ~5,6 Go, idéal français + tool calling sur 16 Go\n"
                    "# Alternative légère/rapide : ollama pull ministral-3:8b\n"
                    "```\n"
                    "**Option B — LM Studio (app macOS MLX + MCP)** :\n"
                    "1. Installez LM Studio (version Apple Silicon).\n"
                    "2. Téléchargez un modèle 8B–9B MLX 4-bit (ex. Qwen3.5 9B ou Qwen3 8B).\n"
                    "3. Onglet **Developer** → démarrez le serveur local sur `http://127.0.0.1:1234/v1`.\n"
                    "4. Sélectionnez `LM Studio` dans *Moteur & RGPD* ci-dessous puis cliquez sur **Rafraîchir**."
                )

    # ------------------------------------------------------------------
    # Disposition 2 colonnes : Historique (gauche) / Chat (droite)
    # ------------------------------------------------------------------
    col_hist, col_chat = st.columns([0.27, 0.73], gap="large")

    with col_hist:
        if st.button("➕ Nouvelle conversation", type="primary", use_container_width=True):
            new_id = store.create_conversation(
                title="Nouvelle conversation",
                backend=ss["_assistant_backend"],
                model=ss.get("_assistant_model") or "",
                demo_mode=bool(ss["_assistant_demo_mode"]),
            )
            ss["_assistant_active_conv"] = new_id
            st.rerun()

        search_q = st.text_input(
            "Rechercher une conversation",
            placeholder="Client, sujet, contrat…",
            label_visibility="collapsed",
        )
        conversations = store.list_conversations(search=search_q, limit=100)
        active_id = ss.get("_assistant_active_conv")

        st.caption(f"Historique local ({len(conversations)})")
        with st.container(height=340, border=True):
            if not conversations:
                st.caption("Aucune conversation enregistrée.")
            else:
                for conv in conversations:
                    is_active = conv["id"] == active_id
                    prefix = "▸ " if is_active else ""
                    label = f"{prefix}{conv['title']}"
                    if st.button(
                        label,
                        key=f"conv_sel_{conv['id']}",
                        type="primary" if is_active else "secondary",
                        use_container_width=True,
                    ):
                        ss["_assistant_active_conv"] = conv["id"]
                        st.rerun()
                    st.caption(f"  {_format_short_ts(conv['updated_at'])}")

        if active_id:
            active_conv = store.get_conversation(active_id)
            if active_conv:
                with st.expander("✏️ Gérer la conversation active", expanded=False):
                    new_title = st.text_input(
                        "Renommer",
                        value=active_conv["title"],
                        key=f"rename_input_{active_id}",
                    )
                    c_ren, c_del = st.columns(2)
                    with c_ren:
                        if st.button("Renommer", key=f"rename_btn_{active_id}", use_container_width=True):
                            store.rename_conversation(active_id, new_title)
                            st.rerun()
                    with c_del:
                        if st.button("🗑️ Supprimer", key=f"del_btn_{active_id}", use_container_width=True):
                            store.delete_conversation(active_id)
                            remaining = store.list_conversations(limit=1)
                            ss["_assistant_active_conv"] = remaining[0]["id"] if remaining else None
                            st.rerun()

        with st.expander("⚙️ Moteur & RGPD", expanded=is_hybrid and not health.get("ok")):
            backend_options = ["ollama", "lmstudio", "gemini_hybrid"]
            backend_labels = {
                "ollama": "Ollama (100 % local — 127.0.0.1:11434)",
                "lmstudio": "LM Studio (100 % local — 127.0.0.1:1234/v1)",
                "gemini_hybrid": "⚡ Hybride (Sas RGPD local → API Gemini)",
            }
            cur_b_idx = (
                backend_options.index(ss["_assistant_backend"])
                if ss["_assistant_backend"] in backend_options
                else 0
            )
            backend_choice = st.radio(
                "Moteur",
                options=backend_options,
                format_func=lambda x: backend_labels[x],
                index=cur_b_idx,
                key="assistant_backend_radio",
            )
            if backend_choice != ss["_assistant_backend"]:
                ss["_assistant_backend"] = backend_choice
                ss["_assistant_health"] = None
                st.rerun()

            if ss["_assistant_backend"] == "gemini_hybrid":
                has_key = bool(load_gemini_api_key())
                if has_key:
                    st.caption("🔑 Clé API Gemini présente dans le coffre chiffré local.")
                elif gemini_api_key_exists():
                    st.warning("Coffre présent mais clé illisible — saisissez une nouvelle clé.")
                else:
                    st.info("Aucune clé API Gemini enregistrée dans le coffre local.")

                new_gem_key = st.text_input(
                    "Clé API Gemini (stockage chiffré local)",
                    type="password",
                    key="assistant_gemini_key_input",
                    placeholder="Collez votre clé AI Studio…",
                )
                if st.button(
                    "💾 Enregistrer la clé Gemini",
                    disabled=not bool((new_gem_key or "").strip()),
                    use_container_width=True,
                ):
                    try:
                        save_gemini_api_key(new_gem_key.strip())
                        ss["_assistant_health"] = None
                        st.success("Clé enregistrée dans le coffre chiffré.")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

                if st.button("🔄 Rafraîchir les modèles", use_container_width=True):
                    _refresh_health(force=True)
                    st.rerun()

                models = health.get("models") or []
                if models:
                    cur_idx = models.index(ss["_assistant_model"]) if ss.get("_assistant_model") in models else 0
                    ss["_assistant_model"] = st.selectbox("Modèle Gemini", options=models, index=cur_idx)
                else:
                    st.caption("Aucun modèle Gemini détecté.")

                ss["_assistant_demo_mode"] = st.checkbox(
                    "Mode démo (--demo)",
                    value=bool(ss["_assistant_demo_mode"]),
                    help="Utilise uniquement les données fictives DEMO (coffre isolé en mémoire).",
                )
                st.checkbox(
                    "Pseudonymiser la CLI (--anonymize)",
                    value=True,
                    disabled=True,
                    help="Verrouillé et obligatoire en Mode Hybride (Sas RGPD local).",
                )
            else:
                if ss["_assistant_backend"] == "ollama":
                    url_input = st.text_input("URL locale Ollama", value=ss["_assistant_ollama_url"])
                    if url_input != ss["_assistant_ollama_url"]:
                        try:
                            ss["_assistant_ollama_url"] = validate_localhost_url(url_input)
                            ss["_assistant_health"] = None
                        except ValueError as exc:
                            st.error(str(exc))
                else:
                    url_input = st.text_input("URL locale LM Studio", value=ss["_assistant_lmstudio_url"])
                    if url_input != ss["_assistant_lmstudio_url"]:
                        try:
                            ss["_assistant_lmstudio_url"] = validate_localhost_url(url_input)
                            ss["_assistant_health"] = None
                        except ValueError as exc:
                            st.error(str(exc))

                if st.button("🔄 Rafraîchir les modèles", use_container_width=True):
                    _refresh_health(force=True)
                    st.rerun()

                models = health.get("models") or []
                if models:
                    cur_idx = models.index(ss["_assistant_model"]) if ss.get("_assistant_model") in models else 0
                    ss["_assistant_model"] = st.selectbox("Modèle local", options=models, index=cur_idx)
                else:
                    st.caption("Aucun modèle détecté.")

                ctx_options = [8192, 16384, 32768]
                ctx_idx = ctx_options.index(ss["_assistant_num_ctx"]) if ss["_assistant_num_ctx"] in ctx_options else 1
                ss["_assistant_num_ctx"] = st.selectbox(
                    "Contexte (num_ctx)",
                    options=ctx_options,
                    index=ctx_idx,
                    help="16384 recommandé sur MacBook Pro M1 16 Go.",
                )
                ss["_assistant_disable_thinking"] = st.checkbox(
                    "Mode rapide M1 (désactiver le thinking)",
                    value=bool(ss["_assistant_disable_thinking"]),
                )
                ss["_assistant_demo_mode"] = st.checkbox(
                    "Mode démo (--demo)",
                    value=bool(ss["_assistant_demo_mode"]),
                    help="Utilise uniquement les données fictives DEMO.",
                )
                ss["_assistant_anonymize"] = st.checkbox(
                    "Pseudonymiser la CLI (--anonymize)",
                    value=bool(ss["_assistant_anonymize"]),
                    help="Optionnel en local (désactivé par défaut car 100 % hors cloud).",
                )

        with st.expander("🛡️ Conformité RGPD & Audit", expanded=False):
            st.caption(f"Base SQLite locale :\n`{store.db_path}`")
            logs = store.get_audit_log(limit=15)
            if logs:
                st.markdown("**15 derniers appels CLI :**")
                for row in logs:
                    flag = " [CONFIRMÉ]" if row["write_confirmed"] else ""
                    st.caption(
                        f"• `{_format_short_ts(row['timestamp'])}` — `{row['tool_name']}` "
                        f"(`{row['status']}`{flag})"
                    )
            else:
                st.caption("Journal d'audit vide.")

            confirm_purge = st.checkbox("Je confirme vouloir tout effacer", key="rgpd_confirm_purge")
            if st.button(
                "🗑️ Purger tout l'historique (RGPD)",
                disabled=not confirm_purge,
                use_container_width=True,
            ):
                store.purge_all()
                ss["_assistant_active_conv"] = None
                st.success("Historique local, journal d'audit et graphiques temporaires supprimés.")
                st.rerun()

        with st.expander("🔌 Serveur MCP (LM Studio / OpenCode)", expanded=False):
            st.caption(
                "Copiez ce bloc dans `mcp.json` (LM Studio) ou votre config OpenCode "
                "pour partager exactement les mêmes outils et garde-fous :"
            )
            mcp_compact = st.checkbox(
                "Mode compact 3 outils (recommandé pour LM Studio Bionic)",
                value=True,
                key="mcp_config_compact_toggle",
            )
            mcp_cfg = build_mcp_client_config(
                demo_mode=bool(ss["_assistant_demo_mode"]),
                compact=bool(mcp_compact),
            )
            st.code(json.dumps(mcp_cfg, ensure_ascii=False, indent=2), language="json")

    with col_chat:
        active_id = ss.get("_assistant_active_conv")
        messages = store.get_messages(active_id) if active_id else []

        chat_container = st.container()
        with chat_container:
            if not messages:
                st.markdown(
                    "### Comment puis-je vous aider ?\n"
                    "Posez une question en français pour piloter `cli_suivi.py` en local "
                    "(analyses contrats, graphiques, bilans PPTX/PDF, listes de fonds types, simulations dry-run)."
                )
                q_cols = st.columns(2)
                for idx, (btn_lbl, btn_prompt) in enumerate(_QUICK_PROMPTS):
                    with q_cols[idx % 2]:
                        if st.button(btn_lbl, key=f"quick_prompt_{idx}", use_container_width=True):
                            ss["_assistant_pending_prompt"] = btn_prompt
                            st.rerun()
            else:
                for msg in messages:
                    role = msg["role"]
                    with st.chat_message(role):
                        if role == "assistant":
                            _render_privacy_report(msg.get("privacy_report"))
                            _render_tool_events(msg.get("tool_events") or [])
                        st.markdown(msg["content"])
                        if role == "assistant":
                            _render_charts(msg.get("charts") or {})
                            _render_artifacts(msg.get("artifacts") or [], msg["id"])
                            _render_pending_and_otp(store, active_id, msg)

        pending_prompt = ss.pop("_assistant_pending_prompt", None) if "_assistant_pending_prompt" in ss else None
        user_input = st.chat_input(
            "Pilotez Suivi AV/PER en langage naturel (ex: Synthèse du contrat de MARTIN Sophie)..."
        )
        prompt_to_run = pending_prompt or user_input
        if prompt_to_run:
            _process_user_prompt(store, health, prompt_to_run, chat_container)


render_page()
