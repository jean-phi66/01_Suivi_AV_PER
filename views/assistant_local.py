"""Vue Streamlit intégrée : Assistant local RGPD pour piloter cli_suivi.py en langage naturel."""

from __future__ import annotations

import html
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


def _get_store() -> ConversationStore:
    store = ss.get("_assistant_store")
    if not isinstance(store, ConversationStore):
        store = ConversationStore()
        ss["_assistant_store"] = store
    return store


def _init_state(store: ConversationStore) -> None:
    ss.setdefault("_assistant_backend", "gemini_hybrid")
    ss.setdefault("_assistant_ollama_url", DEFAULT_OLLAMA_URL)
    ss.setdefault("_assistant_lmstudio_url", DEFAULT_LMSTUDIO_URL)
    ss.setdefault("_assistant_num_ctx", 16384)
    ss.setdefault("_assistant_disable_thinking", True)
    ss.setdefault("_assistant_demo_mode", bool(DEMO_MODE))
    ss.setdefault("_assistant_anonymize", True)
    ss.setdefault("_assistant_model", "gemini-2.5-flash")
    ss.setdefault("_assistant_health", None)
    ss.setdefault("_assistant_show_search", False)
    ss.setdefault("_assistant_search_query", "")

    if "_assistant_active_conv" not in ss or not ss["_assistant_active_conv"]:
        convs = store.list_conversations(limit=1)
        ss["_assistant_active_conv"] = convs[0]["id"] if convs else None


def _is_cloud_hybrid(backend: str | None) -> bool:
    return str(backend or "").strip().lower() in {"gemini_hybrid", "antigravity_cli"}


def _current_base_url() -> str:
    backend = ss["_assistant_backend"]
    if backend == "gemini_hybrid":
        return GEMINI_API_BASE_URL
    if backend == "antigravity_cli":
        return "antigravity-cli://local"
    return ss["_assistant_ollama_url"] if backend == "ollama" else ss["_assistant_lmstudio_url"]


def _refresh_health(force: bool = False) -> dict[str, Any]:
    backend = ss["_assistant_backend"]
    base_url = _current_base_url()
    cache_key = f"{backend}|{base_url}"
    cached = ss.get("_assistant_health")
    if not force and isinstance(cached, dict) and cached.get("_key") == cache_key:
        return cached
    info = check_backend_health(backend, base_url, timeout=20 if backend == "antigravity_cli" else 2)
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


def _render_sidebar_privacy_audit(messages: list[dict[str, Any]], active_id: str | None) -> None:
    """Affiche l'audit RGPD complet (prompt, retours d'outils et réponse brute) dans le rail latéral."""
    hybrid_entries: list[tuple[int, dict[str, Any]]] = []
    for idx, msg in enumerate(messages or []):
        if msg.get("role") == "assistant" and isinstance(msg.get("privacy_report"), dict):
            hybrid_entries.append((idx, msg["privacy_report"]))

    if not hybrid_entries:
        with st.expander("🛡️ Audit RGPD", expanded=False):
            st.caption("Aucun échange cloud/hybride dans cette discussion.")
        return

    latest_rep = hybrid_entries[-1][1]
    latest_total = int(
        latest_rep.get("total_pseudonyms_exchanged")
        if latest_rep.get("total_pseudonyms_exchanged") is not None
        else (latest_rep.get("total_replacements") or 0)
    )
    exp_label = (
        f"🛡️ Audit RGPD ({latest_total} jeton{'s' if latest_total > 1 else ''})"
        if latest_total > 0
        else "🛡️ Audit RGPD"
    )
    with st.expander(exp_label, expanded=False):
        if len(hybrid_entries) > 1:
            options = list(range(len(hybrid_entries)))
            sel_pos = st.selectbox(
                "Échange inspecté",
                options=options,
                index=len(options) - 1,
                format_func=lambda i: (
                    f"#{i + 1} — "
                    + (
                        "agy"
                        if hybrid_entries[i][1].get("mode") == "antigravity_cli"
                        else "Gemini"
                    )
                    + (
                        " (dernier)"
                        if i == len(hybrid_entries) - 1
                        else ""
                    )
                ),
                key=f"asst_audit_sel_{active_id or 'none'}",
            )
            rep = hybrid_entries[sel_pos][1]
        else:
            rep = latest_rep

        target_lbl = "Antigravity CLI (agy)" if rep.get("mode") == "antigravity_cli" else "API Gemini"
        v_cli = int(rep.get("vault_clients_count") or 0)
        v_ctr = int(rep.get("vault_contracts_count") or 0)
        st.caption(
            f"Moteur : **{target_lbl}** · Coffre local : **{v_cli}** client(s), **{v_ctr}** contrat(s)."
        )
        if rep.get("skill_loaded"):
            st.caption("📘 Guide métier `SKILL.md` chargé.")

        prompt_masked = int(rep.get("total_replacements") or 0)
        st.markdown(f"**1. Prompt envoyé** ({prompt_masked} masquage(s))")
        anon_prompt = str(rep.get("anonymized_prompt") or "")
        if anon_prompt:
            st.code(anon_prompt, language="text")

        tools_count = int(rep.get("tools_sent_count") or 0)
        t_c = int(rep.get("tools_client_tokens") or 0)
        t_ctr = int(rep.get("tools_contract_tokens") or 0)
        t_p = int(rep.get("tools_pattern_masks") or 0)
        st.markdown(f"**2. Retours CLI transmis** ({tools_count} appel(s))")
        if tools_count > 0:
            st.caption(
                f"`CLIENT_NNN` : **{t_c}** · `CTR_NNN` : **{t_ctr}** · Motifs : **{t_p}**"
            )
            for tp in rep.get("tool_payloads_sent") or []:
                t_name = str(tp.get("tool_name") or "outil")
                t_step = int(tp.get("step") or 1)
                tc_c = int(tp.get("client_tokens") or 0)
                tc_ctr = int(tp.get("contract_tokens") or 0)
                st.caption(
                    f"• Étape {t_step} `{t_name}` (`{tc_c}` client(s), `{tc_ctr}` contrat(s))"
                )
                prev = str(tp.get("payload_preview") or "")
                if prev:
                    st.code(prev, language="text")
        else:
            st.caption("Aucun retour d'outil transmis (ou ancien message sans détail d'outil).")

        r_c = int(rep.get("response_client_tokens_restored") or 0)
        r_ctr = int(rep.get("response_contract_tokens_restored") or 0)
        anon_reply = str(rep.get("anonymized_reply_preview") or "")
        st.markdown("**3. Réponse brute reçue**")
        if anon_reply:
            st.caption(
                f"Restaurés localement : **{r_c}** nom(s), **{r_ctr}** n° contrat."
            )
            st.code(anon_reply, language="text")
        else:
            st.caption("Aperçu non enregistré pour cet échange.")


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
    anonymize = False if _is_cloud_hybrid(ss["_assistant_backend"]) else bool(ss["_assistant_anonymize"])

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
        anonymize_otp = False if _is_cloud_hybrid(ss["_assistant_backend"]) else bool(ss["_assistant_anonymize"])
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
    is_agy = backend == "antigravity_cli"
    is_hybrid = _is_cloud_hybrid(backend)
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
        if is_agy:
            err_health = (
                "🔴 Antigravity CLI (`agy`) non prêt ou aucun modèle sélectionné. "
                "Vérifiez que `agy` est authentifié (`agy` dans un terminal), "
                "puis cliquez sur **🔄 Rafraîchir les modèles** dans **⚙️ Paramètres → Moteur**."
            )
        elif is_hybrid:
            err_health = (
                "🔴 API Gemini non prête ou aucun modèle sélectionné. "
                "Renseignez votre clé API Gemini dans **⚙️ Paramètres → Moteur**, "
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
        if is_agy:
            return f"🚀 Étape {current_step} — Appel Antigravity CLI (agy, isolé RGPD) ({elapsed:.1f}s)…"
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
        elif is_agy:
            placeholder.markdown(f"🚀 Appel Antigravity CLI `{model}` (dossier temporaire vide, données pseudonymisées)… ({elapsed:.1f}s)")
        elif is_hybrid:
            placeholder.markdown(f"⚡ Appel API Gemini `{model}` (texte pseudonymisé par le sas RGPD)… ({elapsed:.1f}s)")
        else:
            placeholder.markdown(f"⏳ Lecture du contexte / chargement `{model}` sur M1… ({elapsed:.1f}s)")

    with chat_container:
        with st.chat_message("user"):
            st.markdown(text)

        with st.chat_message("assistant"):
            init_label = (
                f"🛡️ Préparation du sas RGPD local → Antigravity CLI ({model})…"
                if is_agy
                else (
                    f"🛡️ Préparation du sas RGPD local → Gemini ({model})…"
                    if is_hybrid
                    else f"🧠 Étape 1 — Préparation du modèle local ({model})…"
                )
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
                        if is_agy:
                            status_box.update(label="🔴 Erreur Antigravity CLI", state="error", expanded=True)
                            content_err = (
                                f"🔴 Impossible de communiquer avec Antigravity CLI (`agy`) : `{err_msg}`.\n\n"
                                "Vérifiez votre session `agy` et votre connexion réseau."
                            )
                        elif is_hybrid:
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


def _inject_gemini_css() -> None:
    """Injecte un style épuré façon Gemini / Bionic scopé uniquement à la page Assistant."""
    st.markdown(
        """
<style>
section[data-testid="stMain"]:has(.st-key-asst_root) .block-container {
    padding-top: 3.75rem;
    padding-bottom: 1.25rem;
    max-width: 100%;
}

/* Rail gauche épuré façon Gemini */
.st-key-asst_rail {
    background: #F8F9FA;
    border: 1px solid #ECEFF1;
    border-radius: 20px;
    padding: 14px 10px 10px 10px;
}

.asst-rail-brand {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 1.02rem;
    font-weight: 600;
    color: #1F2937;
    padding: 2px 6px;
    letter-spacing: -0.01em;
}

.asst-section-lbl {
    font-size: 0.72rem;
    font-weight: 600;
    color: #6B7280;
    padding: 8px 8px 2px 8px;
    letter-spacing: 0.02em;
}

/* Boutons d'action tertiaires et popovers dans le rail */
.st-key-asst_rail button[kind="tertiary"],
.st-key-asst_rail [data-testid="stPopover"] > div > button {
    justify-content: flex-start;
    text-align: left;
    border-radius: 999px;
    padding: 0.34rem 0.6rem;
    min-height: 2.05rem;
    font-size: 0.87rem;
    color: #1F2937;
    border: none;
    background: transparent;
    box-shadow: none;
    transition: background-color 0.14s ease;
}

.st-key-asst_rail button[kind="tertiary"]:hover,
.st-key-asst_rail [data-testid="stPopover"] > div > button:hover {
    background: #ECEFF1;
    color: #111827;
    border: none;
}

/* Lignes de conversation */
[class*="st-key-asst_conv_row_"],
[class*="st-key-asst_conv_active_"] {
    border-radius: 999px;
    padding: 0 2px;
    transition: background-color 0.14s ease;
}

[class*="st-key-asst_conv_row_"]:hover {
    background: #ECEFF1;
}

[class*="st-key-asst_conv_active_"] {
    background: #E3E7EC;
}

[class*="st-key-asst_conv_active_"] button[kind="tertiary"] {
    font-weight: 600;
    color: #0F172A;
}

[class*="st-key-asst_conv_row_"] [data-testid="column"]:first-child button p,
[class*="st-key-asst_conv_active_"] [data-testid="column"]:first-child button p {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 100%;
    text-align: left;
    margin: 0;
}

/* Menu contextuel discret "⋯" */
[class*="st-key-asst_conv_row_"] [data-testid="stPopover"] button,
[class*="st-key-asst_conv_active_"] [data-testid="stPopover"] button {
    opacity: 0.35;
    padding: 0 0.25rem;
    min-height: 1.9rem;
    justify-content: center;
    border: none;
    background: transparent;
    border-radius: 999px;
    transition: opacity 0.14s ease, background-color 0.14s ease;
}

[class*="st-key-asst_conv_row_"]:hover [data-testid="stPopover"] button,
[class*="st-key-asst_conv_active_"] [data-testid="stPopover"] button,
[class*="st-key-asst_conv_row_"] [data-testid="stPopover"] button:hover,
[class*="st-key-asst_conv_active_"] [data-testid="stPopover"] button:hover {
    opacity: 1;
    background: rgba(15, 23, 42, 0.06);
}

[class*="st-key-asst_conv_row_"] [data-testid="stPopover"] button svg,
[class*="st-key-asst_conv_active_"] [data-testid="stPopover"] button svg {
    display: none;
}

/* Menu contextuel compact par conversation (style macOS / Gemini) */
[data-testid="stPopoverBody"]:has([class*="st-key-asst_ctx_menu_"]) {
    padding: 8px 10px !important;
    min-width: 215px !important;
    max-width: 245px !important;
    border-radius: 14px !important;
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12) !important;
}

[class*="st-key-asst_ctx_menu_"],
[class*="st-key-asst_ctx_menu_"] [data-testid="stVerticalBlock"] {
    gap: 0.28rem !important;
}

[class*="st-key-asst_ctx_menu_"] [data-testid="stMarkdownContainer"] {
    margin-bottom: 0 !important;
    min-height: auto !important;
}

.asst-ctx-meta {
    display: block;
    font-size: 0.72rem;
    color: #6B7280;
    padding: 2px 6px 6px 6px;
    margin-bottom: 4px;
    border-bottom: 1px solid #ECEFF1;
    line-height: 1.35;
}

.asst-ctx-sep {
    height: 1px;
    background: #ECEFF1;
    margin: 3px 0;
}

[class*="st-key-asst_ctx_menu_"] button {
    justify-content: flex-start !important;
    text-align: left !important;
    min-height: 1.85rem !important;
    padding: 0.18rem 0.5rem !important;
    font-size: 0.85rem !important;
    border-radius: 8px !important;
    border: none !important;
    background: transparent !important;
    box-shadow: none !important;
}

[class*="st-key-asst_ctx_menu_"] button:hover {
    background: #F1F3F4 !important;
}

[class*="st-key-asst_ctx_menu_"] [data-testid="stTextInput"] input {
    min-height: 1.9rem !important;
    height: 1.9rem !important;
    font-size: 0.84rem !important;
    padding: 2px 8px !important;
    border-radius: 8px !important;
}

[class*="st-key-asst_ctx_menu_"] [data-testid="stHorizontalBlock"] [data-testid="column"]:last-child button {
    justify-content: center !important;
    padding: 0 !important;
    min-height: 1.9rem !important;
}

/* Bouton supprimer rouge discret dans le menu contextuel */
[class*="st-key-asst_del_btn_"] button {
    color: #C62828 !important;
    justify-content: flex-start !important;
    border-radius: 8px !important;
}

[class*="st-key-asst_del_btn_"] button:hover {
    background: #FEECEC !important;
    color: #991B1B !important;
}

/* Séparateur discret du pied de rail */
.asst-rail-divider {
    height: 1px;
    background: #E5E7EB;
    margin: 8px 6px 6px 6px;
}

/* Expander d'audit RGPD compact dans le rail latéral */
.st-key-asst_rail [data-testid="stExpander"] {
    border: 1px solid #E5E7EB;
    border-radius: 12px;
    background: #FFFFFF;
    margin: 4px 2px 6px 2px;
}

.st-key-asst_rail [data-testid="stExpander"] summary {
    padding: 0.36rem 0.6rem;
    font-size: 0.84rem;
    font-weight: 500;
}

.st-key-asst_rail [data-testid="stExpander"] pre,
.st-key-asst_rail [data-testid="stExpander"] code {
    font-size: 0.72rem;
    max-height: 180px;
}

/* Zone de chat centrée façon Gemini */
.st-key-asst_canvas {
    max-width: 780px;
    margin: 0 auto;
    padding-top: 2px;
}

.asst-topbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
    padding: 4px 2px 14px 2px;
    margin-bottom: 6px;
}

.asst-pills-left,
.asst-pills-right {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
}

.asst-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    font-size: 0.78rem;
    font-weight: 500;
    padding: 4px 10px;
    border-radius: 999px;
    border: 1px solid #E5E7EB;
    background: #F8FAFC;
    color: #334155;
    white-space: nowrap;
}

.asst-pill-ok {
    background: #ECFDF5;
    border-color: #A7F3D0;
    color: #065F46;
}

.asst-pill-err {
    background: #FEF2F2;
    border-color: #FECACA;
    color: #991B1B;
}

.asst-pill-hybrid {
    background: #FFFBEB;
    border-color: #FDE68A;
    color: #92400E;
}

.asst-pill-demo {
    background: #EFF6FF;
    border-color: #BFDBFE;
    color: #1D4ED8;
}

/* État vide centré */
.asst-welcome {
    text-align: center;
    padding: 12vh 16px 24px 16px;
}

.asst-welcome-title {
    font-size: 1.95rem;
    font-weight: 600;
    color: #1F2937;
    letter-spacing: -0.02em;
    margin-bottom: 0;
}

/* Bulles utilisateur à droite & réponses assistant ouvertes */
.st-key-asst_canvas [data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) {
    background: transparent;
    border: none;
    padding: 4px 0;
    justify-content: flex-end;
}

.st-key-asst_canvas [data-testid="stChatMessageAvatarUser"],
.st-key-asst_canvas [data-testid="stChatMessageAvatarAssistant"] {
    display: none;
}

.st-key-asst_canvas [data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [data-testid="stChatMessageContent"] {
    background: #EEF2F6;
    color: #111827;
    border-radius: 22px;
    padding: 0.65rem 1.05rem;
    width: fit-content;
    max-width: 78%;
    margin-left: auto;
    flex: 0 1 auto;
}

.st-key-asst_canvas [data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [data-testid="stChatMessageContent"] p {
    margin: 0 !important;
    line-height: 1.45;
}

.st-key-asst_canvas [data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) [data-testid="stChatMessageContent"] p + p {
    margin-top: 0.4rem !important;
}

.st-key-asst_canvas [data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarAssistant"]) {
    background: transparent;
    border: none;
    padding: 10px 0 16px 0;
}

.st-key-asst_canvas [data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarAssistant"]) [data-testid="stChatMessageContent"] {
    line-height: 1.62;
    color: #1F2937;
}

/* Expanders (Audit RGPD & CLI) en cartes légères */
.st-key-asst_canvas [data-testid="stExpander"] {
    border: 1px solid #E5E7EB;
    border-radius: 14px;
    background: #F8FAFC;
    margin-bottom: 6px;
}

/* Barre de saisie flottante arrondie façon Gemini */
section[data-testid="stMain"]:has(.st-key-asst_root) [data-testid="stChatInput"] {
    max-width: 780px;
    margin: 0 auto;
    border-radius: 26px;
    border: 1px solid #DDE3EA;
    background: #FFFFFF;
    box-shadow: 0 4px 20px rgba(15, 23, 42, 0.08);
    padding: 4px 8px;
}

section[data-testid="stMain"]:has(.st-key-asst_root) [data-testid="stChatInput"] > div {
    border: none !important;
    background: transparent !important;
}

.asst-footer-note {
    text-align: center;
    font-size: 0.75rem;
    color: #6B7280;
    margin-top: 8px;
    padding-bottom: 4px;
}
</style>
        """,
        unsafe_allow_html=True,
    )


def _render_conversation_row(
    store: ConversationStore,
    conv: dict[str, Any],
    *,
    is_active: bool,
) -> None:
    cid = str(conv["id"])
    raw_title = str(conv.get("title") or "Nouvelle conversation")
    is_pinned = bool(conv.get("pinned"))
    row_key = f"asst_conv_active_{cid}" if is_active else f"asst_conv_row_{cid}"

    with st.container(key=row_key):
        c_title, c_menu = st.columns([0.82, 0.18], gap="small", vertical_alignment="center")
        with c_title:
            if st.button(
                raw_title,
                key=f"conv_sel_{cid}",
                type="tertiary",
                use_container_width=True,
                help=raw_title,
            ):
                ss["_assistant_active_conv"] = cid
                st.rerun()
        with c_menu:
            with st.popover("⋯", help="Options de la discussion"):
                with st.container(key=f"asst_ctx_menu_{cid}"):
                    updated_ts = html.escape(_format_short_ts(str(conv.get("updated_at") or "")))
                    st.markdown(f'<div class="asst-ctx-meta">{updated_ts}</div>', unsafe_allow_html=True)

                    pin_lbl = "📌 Désépingler" if is_pinned else "📌 Épingler"
                    if st.button(pin_lbl, key=f"pin_btn_{cid}", type="tertiary", use_container_width=True):
                        store.toggle_pin_conversation(cid)
                        st.rerun()

                    st.markdown('<div class="asst-ctx-sep"></div>', unsafe_allow_html=True)

                    c_ren_in, c_ren_ok = st.columns([0.8, 0.2], gap="small", vertical_alignment="center")
                    with c_ren_in:
                        new_title = st.text_input(
                            "Renommer la discussion",
                            value=raw_title,
                            key=f"ren_in_{cid}",
                            label_visibility="collapsed",
                            placeholder="Nouveau titre…",
                        )
                    with c_ren_ok:
                        if st.button("✓", key=f"ren_btn_{cid}", type="tertiary", use_container_width=True, help="Enregistrer le nom"):
                            if new_title and new_title.strip():
                                store.rename_conversation(cid, new_title)
                                st.rerun()

                    st.markdown('<div class="asst-ctx-sep"></div>', unsafe_allow_html=True)

                    with st.container(key=f"asst_del_btn_{cid}"):
                        if st.button("🗑️ Supprimer", key=f"del_btn_{cid}", type="tertiary", use_container_width=True):
                            store.delete_conversation(cid)
                            if ss.get("_assistant_active_conv") == cid:
                                remaining = store.list_conversations(limit=1)
                                ss["_assistant_active_conv"] = remaining[0]["id"] if remaining else None
                            st.rerun()


def _render_engine_popover(health: dict[str, Any], is_hybrid: bool) -> None:
    backend_options = ["ollama", "lmstudio", "gemini_hybrid", "antigravity_cli"]
    backend_labels = {
        "ollama": "Ollama (100 % local — 127.0.0.1:11434)",
        "lmstudio": "LM Studio (100 % local — 127.0.0.1:1234/v1)",
        "gemini_hybrid": "⚡ Hybride (Sas RGPD local → API Gemini)",
        "antigravity_cli": "🚀 Hybride (Sas RGPD local → Antigravity CLI agy)",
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

        models = list(health.get("models") or [])
        c_g_ref, c_g_probe = st.columns(2, gap="small")
        with c_g_ref:
            if st.button("🔄 Rafraîchir", key="asst_gemini_refresh_btn", use_container_width=True):
                ss.pop("_assistant_probe_summary", None)
                _refresh_health(force=True)
                st.rerun()
        with c_g_probe:
            if st.button(
                "🧪 Vérifier l'accès",
                key="asst_gemini_probe_btn",
                use_container_width=True,
                disabled=not models,
                help="Envoie un micro-ping (1 token) sur chaque modèle pour masquer ceux à quota 0 ou incompatibles.",
            ):
                from local_llm_client import probe_accessible_gemini_models

                with st.spinner("Vérification de l'accès aux modèles Gemini..."):
                    probe = probe_accessible_gemini_models(models)
                accessible = list(probe.get("accessible") or [])
                tested = int(probe.get("tested_count") or len(models))
                if not probe.get("ok"):
                    st.error(str(probe.get("error") or "Échec du test d'accès."))
                elif accessible:
                    updated_health = dict(health)
                    updated_health["models"] = accessible
                    updated_health["recommended"] = accessible[0]
                    ss["_assistant_health"] = updated_health
                    ss["_ai_advisor_gemini_health"] = updated_health
                    if ss.get("_assistant_model") not in accessible:
                        ss["_assistant_model"] = accessible[0]
                    ss["_assistant_probe_summary"] = f"✅ {len(accessible)}/{tested} modèles accessibles sur votre clé API."
                    st.rerun()
                else:
                    ss["_assistant_probe_summary"] = f"⚠️ 0/{tested} modèle accessible (quota ou clé à vérifier)."
                    st.warning("Aucun modèle n'a répondu HTTP 200.")

        if ss.get("_assistant_probe_summary"):
            st.caption(str(ss["_assistant_probe_summary"]))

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
    elif ss["_assistant_backend"] == "antigravity_cli":
        st.caption(
            "🚀 `agy` est exécuté dans un **répertoire temporaire vide** (`--sandbox`, "
            "`--disable-slash-commands`, variables `ANTIGRAVITY_*` retirées) — aucune clé API requise."
        )
        if st.button("🔄 Rafraîchir les modèles", key="asst_agy_refresh_btn", use_container_width=True):
            _refresh_health(force=True)
            st.rerun()

        models = list(health.get("models") or [])
        labels = dict(health.get("labels") or {})
        if models:
            cur_idx = models.index(ss["_assistant_model"]) if ss.get("_assistant_model") in models else 0
            ss["_assistant_model"] = st.selectbox(
                "Modèle Antigravity",
                options=models,
                index=cur_idx,
                format_func=lambda m: labels.get(m, m),
            )
        else:
            st.caption("Aucun modèle Antigravity détecté.")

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

    if not health.get("ok"):
        st.divider()
        st.caption(str(health.get("error") or "Moteur non joignable."))
        if ss["_assistant_backend"] == "antigravity_cli":
            st.markdown(
                "Assurez-vous que `agy` est installé et authentifié : lancez **`agy`** une fois "
                "dans un terminal, puis cliquez sur **🔄 Rafraîchir les modèles**."
            )
        elif is_hybrid:
            st.markdown(
                "Enregistrez votre clé API Gemini ci-dessus puis cliquez sur **🔄 Rafraîchir les modèles**."
            )
        else:
            st.markdown(
                "**Ollama (recommandé sur M1 16 Go)** :\n"
                "```bash\n"
                "/opt/homebrew/bin/brew install ollama\n"
                "ollama serve\n"
                "ollama pull qwen3.5:9b\n"
                "```\n"
                "**LM Studio** : onglet **Developer** → démarrez le serveur "
                "`http://127.0.0.1:1234/v1` puis rafraîchissez les modèles."
            )


def render_page() -> None:
    store = _get_store()
    _init_state(store)
    _inject_gemini_css()
    queued_req = ss.pop("_assistant_queued_request", None)
    if isinstance(queued_req, dict):
        req_backend = str(queued_req.get("backend") or "").strip()
        if req_backend in {"ollama", "lmstudio", "gemini_hybrid", "antigravity_cli"}:
            ss["_assistant_backend"] = req_backend
        health = _refresh_health(force=True)
        if queued_req.get("new_conversation", True):
            req_title = str(queued_req.get("title") or "").strip() or _auto_title(str(queued_req.get("prompt") or ""))
            new_cid = store.create_conversation(
                title=req_title,
                backend=ss["_assistant_backend"],
                model=str(ss.get("_assistant_model") or ""),
                demo_mode=bool(ss["_assistant_demo_mode"]),
            )
            ss["_assistant_active_conv"] = new_cid
    else:
        health = _refresh_health(force=False)
    is_agy = ss["_assistant_backend"] == "antigravity_cli"
    is_hybrid = _is_cloud_hybrid(ss["_assistant_backend"])
    active_model = str(ss.get("_assistant_model") or "")
    active_id = ss.get("_assistant_active_conv")
    messages = store.get_messages(active_id) if active_id else []

    with st.container(key="asst_root"):
        col_hist, col_chat = st.columns([0.23, 0.77], gap="medium")

        # ------------------------------------------------------------------
        # Rail gauche façon Gemini : Brand + Nouvelle discussion + Historique + Popovers
        # ------------------------------------------------------------------
        with col_hist:
            with st.container(key="asst_rail"):
                h_left, h_right = st.columns([0.78, 0.22], gap="small", vertical_alignment="center")
                with h_left:
                    st.markdown(
                        '<div class="asst-rail-brand">'
                        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" aria-hidden="true">'
                        '<path d="M12 2L14.6 9.4L22 12L14.6 14.6L12 22L9.4 14.6L2 12L9.4 9.4L12 2Z" '
                        'fill="url(#geminiGrad)"/>'
                        '<defs><linearGradient id="geminiGrad" x1="2" y1="2" x2="22" y2="22">'
                        '<stop offset="0%" stop-color="#4285F4"/>'
                        '<stop offset="50%" stop-color="#9B72CB"/>'
                        '<stop offset="100%" stop-color="#D96570"/>'
                        '</linearGradient></defs></svg>'
                        '<span>Assistant</span>'
                        '</div>',
                        unsafe_allow_html=True,
                    )
                with h_right:
                    if st.button(
                        "🔍",
                        key="asst_search_toggle",
                        type="tertiary",
                        use_container_width=True,
                        help="Rechercher dans l'historique",
                    ):
                        ss["_assistant_show_search"] = not bool(ss["_assistant_show_search"])
                        if not ss["_assistant_show_search"]:
                            ss["_assistant_search_query"] = ""
                        st.rerun()

                if st.button(
                    "✏️  Nouvelle discussion",
                    key="asst_new_chat_btn",
                    type="tertiary",
                    use_container_width=True,
                ):
                    new_id = store.create_conversation(
                        title="Nouvelle conversation",
                        backend=ss["_assistant_backend"],
                        model=active_model,
                        demo_mode=bool(ss["_assistant_demo_mode"]),
                    )
                    ss["_assistant_active_conv"] = new_id
                    st.rerun()

                if ss.get("_assistant_show_search") or ss.get("_assistant_search_query"):
                    search_q = st.text_input(
                        "Rechercher une conversation",
                        value=str(ss.get("_assistant_search_query") or ""),
                        placeholder="Client, sujet, contrat…",
                        label_visibility="collapsed",
                        key="asst_search_input",
                    )
                    ss["_assistant_search_query"] = search_q
                else:
                    search_q = ""

                conversations = store.list_conversations(search=search_q, limit=100)
                active_id = ss.get("_assistant_active_conv")
                pinned_convs = [c for c in conversations if bool(c.get("pinned"))]
                regular_convs = [c for c in conversations if not bool(c.get("pinned"))]

                with st.container(key="asst_conv_list", height=420, border=False):
                    if not conversations:
                        st.caption("Aucune discussion enregistrée.")
                    else:
                        if pinned_convs:
                            st.markdown('<div class="asst-section-lbl">Épinglées</div>', unsafe_allow_html=True)
                            for conv in pinned_convs:
                                _render_conversation_row(store, conv, is_active=(conv["id"] == active_id))
                        if regular_convs:
                            st.markdown('<div class="asst-section-lbl">Toutes</div>', unsafe_allow_html=True)
                            for conv in regular_convs:
                                _render_conversation_row(store, conv, is_active=(conv["id"] == active_id))

                st.markdown('<div class="asst-rail-divider"></div>', unsafe_allow_html=True)

                _render_sidebar_privacy_audit(messages, active_id)

                with st.popover("⚙️  Paramètres", use_container_width=True):
                    tab_moteur, tab_rgpd, tab_mcp = st.tabs(["Moteur", "RGPD & Audit", "MCP"])
                    with tab_moteur:
                        _render_engine_popover(health, is_hybrid)
                    with tab_rgpd:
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
                    with tab_mcp:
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

        # ------------------------------------------------------------------
        # Zone de chat droite centrée et aérée façon Gemini
        # ------------------------------------------------------------------
        with col_chat:
            with st.container(key="asst_canvas"):
                # Barre supérieure minimaliste sur 1 ligne
                if is_agy:
                    mode_pill = '<span class="asst-pill asst-pill-hybrid">🚀 Hybride RGPD → Antigravity CLI</span>'
                elif is_hybrid:
                    mode_pill = '<span class="asst-pill asst-pill-hybrid">🛡️ Hybride RGPD → Gemini</span>'
                else:
                    mode_pill = '<span class="asst-pill">🔒 100 % Local</span>'
                demo_pill = (
                    '<span class="asst-pill asst-pill-demo">🎯 Démo</span>'
                    if bool(ss["_assistant_demo_mode"])
                    else ""
                )
                if health.get("ok"):
                    agy_labels = dict(health.get("labels") or {}) if is_agy else {}
                    safe_model = html.escape(agy_labels.get(active_model, active_model) or "Prêt")
                    conn_pill = f'<span class="asst-pill asst-pill-ok">● {safe_model}</span>'
                else:
                    conn_pill = '<span class="asst-pill asst-pill-err">● Non connecté</span>'

                st.markdown(
                    f'<div class="asst-topbar">'
                    f'<div class="asst-pills-left">{mode_pill}{demo_pill}</div>'
                    f'<div class="asst-pills-right">{conn_pill}</div>'
                    f'</div>',
                    unsafe_allow_html=True,
                )

                chat_container = st.container()
                with chat_container:
                    if not messages:
                        st.markdown(
                            '<div class="asst-welcome">'
                            '<div class="asst-welcome-title">✦ Bonjour</div>'
                            '</div>',
                            unsafe_allow_html=True,
                        )
                    else:
                        for msg in messages:
                            role = msg["role"]
                            with st.chat_message(role):
                                if role == "assistant":
                                    _render_tool_events(msg.get("tool_events") or [])
                                st.markdown(msg["content"])
                                if role == "assistant":
                                    _render_charts(msg.get("charts") or {})
                                    _render_artifacts(msg.get("artifacts") or [], msg["id"])
                                    _render_pending_and_otp(store, active_id, msg)

                user_input = st.chat_input("Écrivez votre demande Suivi AV/PER…")
                footer_txt = (
                    "Sas RGPD local actif : Antigravity CLI (`agy`) isolé dans un dossier temporaire vide, données pseudonymisées."
                    if is_agy
                    else (
                        "Sas RGPD local actif : noms, contrats, emails, téléphones, IBAN et NIR sont pseudonymisés avant envoi à Gemini."
                        if is_hybrid
                        else "100 % local (127.0.0.1) : aucune donnée client ne quitte ce Mac. Historique stocké localement."
                    )
                )
                st.markdown(f'<div class="asst-footer-note">{footer_txt}</div>', unsafe_allow_html=True)

                if user_input:
                    _process_user_prompt(store, health, user_input, chat_container)
                elif isinstance(queued_req, dict) and str(queued_req.get("prompt") or "").strip():
                    _process_user_prompt(store, health, str(queued_req["prompt"]).strip(), chat_container)


render_page()
