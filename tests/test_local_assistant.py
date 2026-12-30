"""Tests automatisés du socle LLM local RGPD, du client SQLite, de la boucle agentique et du serveur MCP."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import hybrid_privacy_gateway
import local_llm_client
import mcp_suivi_av_per
import suivi_local_tools


class TestLocalhostGuard(unittest.TestCase):
    def test_accepts_strict_localhost(self) -> None:
        self.assertEqual(
            local_llm_client.validate_localhost_url("http://127.0.0.1:11434"),
            "http://127.0.0.1:11434",
        )
        self.assertEqual(
            local_llm_client.validate_localhost_url("http://localhost:1234/v1/"),
            "http://localhost:1234/v1",
        )
        self.assertEqual(
            local_llm_client.validate_localhost_url("http://[::1]:11434"),
            "http://[::1]:11434",
        )

    def test_rejects_non_localhost(self) -> None:
        for bad in (
            "https://api.openai.com/v1",
            "http://192.168.1.50:11434",
            "http://ollama.example.com",
            "ftp://localhost:11434",
            "http://user:pass@localhost:11434",
        ):
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    local_llm_client.validate_localhost_url(bad)


class TestWriteGuardsAndPreview(unittest.TestCase):
    def test_write_actions_blocked_without_allow_write(self) -> None:
        cases = [
            ("suivi_arbitrage", {"client": "X", "save": True}),
            ("suivi_arbitrage_progressif", {"client": "X", "create": True}),
            ("suivi_versement", {"client": "X", "montant": 1000, "save": True}),
            ("suivi_versement_programme", {"client": "X", "suspend": True, "save": True}),
            ("suivi_listes_fonds", {"action": "delete", "nom": "Test"}),
            ("suivi_listes_fonds", {"action": "push-quantalys", "nom": "Test"}),
        ]
        with patch("suivi_local_tools.subprocess.run") as mock_run:
            for tool_name, args in cases:
                with self.subTest(tool=tool_name, args=args):
                    res = suivi_local_tools.execute_tool(tool_name, args, allow_write=False)
                    self.assertEqual(res["status"], "confirmation_required")
                    self.assertTrue(res["requires_confirmation"])
                    self.assertTrue(res["cli_preview"])
            mock_run.assert_not_called()

    def test_otp_masked_in_cli_preview(self) -> None:
        cmd = suivi_local_tools.build_cli_command(
            "suivi_sync_apicil",
            {"otp": "987654"},
            demo_mode=True,
            anonymize=False,
        )
        preview = suivi_local_tools.format_cli_preview(cmd)
        self.assertNotIn("987654", preview)
        self.assertIn("--otp ******", preview)

    def test_per_deductible_flag_mapping(self) -> None:
        cmd_true = suivi_local_tools.build_cli_command(
            "suivi_versement",
            {"montant": 500, "per_deductible": True},
        )
        cmd_false = suivi_local_tools.build_cli_command(
            "suivi_versement",
            {"montant": 500, "per_deductible": False},
        )
        self.assertIn("--per-deductible", cmd_true)
        self.assertNotIn("--no-per-deductible", cmd_true)
        self.assertIn("--no-per-deductible", cmd_false)
        self.assertNotIn("--per-deductible", cmd_false)

    def test_placeholder_contrat_ignored(self) -> None:
        cmd = suivi_local_tools.build_cli_command(
            "suivi_arbitrage",
            {"client": "BERNARD Anne", "contrat": "à déterminer"},
        )
        self.assertIn("--client", cmd)
        self.assertNotIn("--contrat", cmd)

    def test_tool_schemas_compact_for_m1_16gb(self) -> None:
        raw = json.dumps(
            suivi_local_tools.get_openai_tool_schemas(),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        self.assertLess(len(raw), 12000, f"Schémas trop lourds : {len(raw)} caractères")

    def test_generate_charts_defaults_to_false(self) -> None:
        fake_proc = MagicMock(returncode=0, stdout='{"status":"ok","command":"summary","data":{}}', stderr="")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            with (
                patch.object(suivi_local_tools, "LOCAL_STATE_DIR", tmp_root),
                patch.object(suivi_local_tools, "ASSISTANT_CHARTS_ROOT", tmp_root / "assistant_charts"),
                patch("suivi_local_tools.subprocess.run", return_value=fake_proc) as mock_run,
            ):
                suivi_local_tools.execute_tool(
                    "suivi_summary",
                    {"client": "BERNARD Anne"},
                    demo_mode=True,
                )
                cmd_default = mock_run.call_args_list[0].args[0]
                self.assertNotIn("--charts-dir", cmd_default)

                suivi_local_tools.execute_tool(
                    "suivi_summary",
                    {"client": "BERNARD Anne", "generate_charts": True},
                    demo_mode=True,
                    conversation_id="unit_charts_flag_check",
                )
                cmd_with_charts = mock_run.call_args_list[1].args[0]
                self.assertIn("--charts-dir", cmd_with_charts)


class TestDemoCliExecution(unittest.TestCase):
    CONV_ID = "unit_test_demo_cleanup"

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._tmp_root = Path(self._tmpdir.name)
        self._p1 = patch.object(suivi_local_tools, "LOCAL_STATE_DIR", self._tmp_root)
        self._p2 = patch.object(suivi_local_tools, "ASSISTANT_CHARTS_ROOT", self._tmp_root / "assistant_charts")
        self._p1.start()
        self._p2.start()

    def tearDown(self) -> None:
        self._p2.stop()
        self._p1.stop()
        self._tmpdir.cleanup()

    def test_clients_demo(self) -> None:
        res = suivi_local_tools.execute_tool(
            "suivi_clients",
            {},
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(res["status"], "ok")
        self.assertGreater(res["raw_result"]["data"]["nb_clients"], 0)
        self.assertLessEqual(len(res["llm_summary"]), 8500)

    def test_clients_and_summary_prenom_nom_and_accents_demo(self) -> None:
        r_anne = suivi_local_tools.execute_tool(
            "suivi_clients",
            {"search": "anne bernard"},
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(r_anne["status"], "ok")
        self.assertIn("BERNARD Anne", r_anne["llm_summary"])

        r_zoe = suivi_local_tools.execute_tool(
            "suivi_clients",
            {"search": "zoe martinez"},
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(r_zoe["status"], "ok")
        self.assertIn("MARTINEZ Zoé", r_zoe["llm_summary"])

        r_av = suivi_local_tools.execute_tool(
            "suivi_clients",
            {"enveloppe": "assurance vie"},
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(r_av["status"], "ok")
        self.assertGreater(r_av["raw_result"]["data"]["nb_contrats"], 0)
        self.assertIn("Assurance-vie", r_av["llm_summary"])

        r_ctx = suivi_local_tools.execute_tool(
            "suivi_arbitrage_context",
            {"client": "anne bernard", "no_suravenir": True, "no_apicil": True},
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(r_ctx["status"], "ok", msg=r_ctx.get("message") or r_ctx["llm_summary"])
        self.assertIn("BERNARD Anne", r_ctx["llm_summary"])

        # Vérifie aussi que resolve_contract_selection résout bien "zoe martinez" -> 2 contrats de MARTINEZ Zoé
        from data_loader import ContractLookupError, load_suivi_dataset, resolve_contract_selection

        dataset = load_suivi_dataset(demo_mode=True, include_history=False)
        with self.assertRaises(ContractLookupError) as ctx_err:
            resolve_contract_selection(dataset, client="zoe martinez")
        self.assertEqual(len(ctx_err.exception.candidates), 2)
        self.assertTrue(all(c["client_name"] == "MARTINEZ Zoé" for c in ctx_err.exception.candidates))

    def test_clients_demo_not_truncated_and_paginated(self) -> None:
        res_all = suivi_local_tools.execute_tool(
            "suivi_clients",
            {},
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(res_all["status"], "ok")
        clients = res_all["raw_result"]["data"]["clients"]
        self.assertGreater(len(clients), 8)
        self.assertNotIn('"_truncated":true', res_all["llm_summary"])
        self.assertIn('"has_more":false', res_all["llm_summary"])
        self.assertIn(clients[0]["client_name"], res_all["llm_summary"])
        self.assertIn(clients[-1]["client_name"], res_all["llm_summary"])

        res_page = suivi_local_tools.execute_tool(
            "suivi_clients",
            {"limit": 5, "offset": 5},
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(res_page["status"], "ok")
        self.assertIn('"shown_contrats":5', res_page["llm_summary"])
        self.assertIn('"offset":5', res_page["llm_summary"])
        self.assertIn('"has_more":true', res_page["llm_summary"])
        self.assertIn('"next_offset":10', res_page["llm_summary"])

    def test_contrats_par_fonds_demo(self) -> None:
        from data_loader import load_suivi_dataset, to_numeric_amount

        dataset = load_suivi_dataset(demo_mode=True, include_history=False)
        df_alloc = dataset["df_allocations"]
        enc = to_numeric_amount(df_alloc["Encours en €"]).fillna(0.0)
        sample_row = df_alloc[enc > 0].iloc[0]
        support_name = str(sample_row["Support"]).strip()
        # Requête tolérante (minuscules, sans accents)
        query = support_name.lower().replace("é", "e").replace("è", "e").replace("ê", "e").replace("à", "a")

        res = suivi_local_tools.execute_tool(
            "suivi_contrats_par_fonds",
            {"query": query},
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(res["status"], "ok")
        data = res["raw_result"]["data"]
        self.assertGreaterEqual(data["nb_contrats"], 1)
        self.assertGreater(data["encours_total_fonds"], 0)
        first = data["detenteurs"][0]
        self.assertIn(first["client_name"], res["llm_summary"])
        self.assertIn(first["contrat_num"], res["llm_summary"])

    def test_summary_demo_generates_charts(self) -> None:
        res = suivi_local_tools.execute_tool(
            "suivi_summary",
            {"client": "BERNARD Anne", "generate_charts": True},
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["charts"], "Au moins un graphique PNG attendu")
        for _label, chart_path in res["charts"].items():
            self.assertTrue(Path(chart_path).is_file(), f"Graphique introuvable : {chart_path}")

    def test_listes_fonds_list_demo(self) -> None:
        res = suivi_local_tools.execute_tool(
            "suivi_listes_fonds",
            {"action": "list"},
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(res["status"], "ok")
        listes = (res["raw_result"].get("data") or {}).get("listes") or []
        self.assertGreaterEqual(len(listes), 1)
        for item in listes:
            lid = item.get("id") or ""
            if lid:
                self.assertIn(lid, res["llm_summary"])
        self.assertNotIn('"_truncated":true', res["llm_summary"])

    def test_fiche_conseil_arbitrage_avec_liste_type_demo(self) -> None:
        pdf_path = self._tmp_root / "fc_arb_demo.pdf"
        res = suivi_local_tools.execute_tool(
            "suivi_arbitrage",
            {
                "client": "BERNARD Anne",
                "desinvest_all": True,
                "liste_type": "xpro_2026_versements_complementaires",
                "fiche_conseil_pdf": str(pdf_path),
                "profil": "Equilibre",
            },
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(res["status"], "ok", msg=res.get("message") or res["llm_summary"])
        self.assertLess(res["duration_s"], 15.0)
        self.assertTrue(pdf_path.is_file(), "PDF Fiche Conseil arbitrage non généré")
        self.assertGreater(pdf_path.stat().st_size, 10_000)
        self.assertIn(str(pdf_path.resolve()), res["artifacts"])

    def test_fiche_conseil_vp_avec_liste_type_demo(self) -> None:
        pdf_path = self._tmp_root / "fc_vp_demo.pdf"
        res = suivi_local_tools.execute_tool(
            "suivi_versement_programme",
            {
                "client": "BERNARD Anne",
                "montant": 250,
                "periodicite": "mensuelle",
                "liste_type": "xpro_2026_versements_programmes",
                "fiche_conseil_pdf": str(pdf_path),
                "fiche_profil": "dynamique",
            },
            demo_mode=True,
            anonymize=False,
            conversation_id=self.CONV_ID,
        )
        self.assertEqual(res["status"], "ok", msg=res.get("message") or res["llm_summary"])
        self.assertLess(res["duration_s"], 15.0)
        self.assertTrue(pdf_path.is_file(), "PDF Fiche Conseil VP non généré")
        self.assertGreater(pdf_path.stat().st_size, 10_000)
        self.assertIn(str(pdf_path.resolve()), res["artifacts"])


class TestConversationStore(unittest.TestCase):
    def test_crud_permissions_audit_and_purge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "assistant_test.db"
            store = local_llm_client.ConversationStore(db_path=db_path)

            mode = stat.S_IMODE(os.stat(db_path).st_mode)
            self.assertEqual(mode, 0o600)

            conv_id = store.create_conversation(
                title="Dossier MARTIN Sophie",
                backend="ollama",
                model="qwen3.5:9b",
                demo_mode=True,
            )
            msg_id = store.add_message(
                conv_id,
                "assistant",
                "Synthèse prête.",
                tool_events=[{"tool_name": "suivi_summary", "status": "ok"}],
                charts={"alloc": "/tmp/fake.png"},
                pending_action={"resolved": False, "tool_name": "suivi_arbitrage"},
            )
            store.log_audit(conv_id, "suivi_summary", "python cli_suivi.py summary --demo", False, "ok")

            self.assertEqual(len(store.list_conversations(search="MARTIN")), 1)
            self.assertEqual(len(store.list_conversations(search="INEXISTANT")), 0)

            msgs = store.get_messages(conv_id)
            self.assertEqual(len(msgs), 1)
            self.assertEqual(msgs[0]["tool_events"][0]["tool_name"], "suivi_summary")

            store.update_message_pending_status(msg_id, pending_action={"resolved": True, "resolution": "confirmed"})
            msgs_after = store.get_messages(conv_id)
            self.assertTrue(msgs_after[0]["pending_action"]["resolved"])

            store.rename_conversation(conv_id, "MARTIN Sophie — PER")
            self.assertEqual(store.get_conversation(conv_id)["title"], "MARTIN Sophie — PER")

            self.assertEqual(len(store.get_audit_log()), 1)

            store.delete_conversation(conv_id)
            self.assertEqual(len(store.list_conversations()), 0)

            # Purge RGPD
            c2 = store.create_conversation("À purger")
            store.add_message(c2, "user", "Bonjour")
            store.log_audit(c2, "suivi_clients", "python cli_suivi.py clients", False, "ok")
            with patch.object(local_llm_client, "ASSISTANT_CHARTS_ROOT", Path(tmp) / "charts_empty"):
                store.purge_all()
            self.assertEqual(len(store.list_conversations()), 0)
            self.assertEqual(len(store.get_audit_log()), 0)


def _make_ollama_stream_response(chunks: list[dict]) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.iter_lines.return_value = [json.dumps(c, ensure_ascii=False) for c in chunks]
    resp.close.return_value = None
    return resp


def _make_sse_response(lines: list[str]) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.iter_lines.return_value = lines
    resp.close.return_value = None
    return resp


class TestAgentLoopMocked(unittest.TestCase):
    def test_agent_streams_ndjson_executes_demo_tool_and_reports_metrics(self) -> None:
        resp_tool = _make_ollama_stream_response(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{"function": {"name": "suivi_clients", "arguments": {}}}],
                    },
                    "done": False,
                },
                {
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                    "prompt_eval_count": 120,
                    "eval_count": 20,
                    "eval_duration": 1_000_000_000,
                },
            ]
        )
        resp_final = _make_ollama_stream_response(
            [
                {"message": {"role": "assistant", "content": "<thi"}, "done": False},
                {"message": {"role": "assistant", "content": "nk>plan interne</th"}, "done": False},
                {"message": {"role": "assistant", "content": "ink>Voici les clients "}, "done": False},
                {"message": {"role": "assistant", "content": "demo trouvés."}, "done": False},
                {
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                    "prompt_eval_count": 200,
                    "eval_count": 30,
                    "eval_duration": 2_000_000_000,
                },
            ]
        )

        tool_events = []
        stream_events = []
        with patch("local_llm_client.requests.post", side_effect=[resp_tool, resp_final]):
            turn = local_llm_client.run_agent_turn(
                backend="ollama",
                base_url="http://127.0.0.1:11434",
                model="qwen3.5:9b",
                history_messages=[],
                user_text="Liste les clients",
                demo_mode=True,
                stream=True,
                on_tool_event=tool_events.append,
                on_event=stream_events.append,
            )

        self.assertEqual(turn["content"], "Voici les clients demo trouvés.")
        self.assertNotIn("plan interne", turn["content"])
        self.assertEqual(len(turn["tool_events"]), 1)
        self.assertEqual(turn["tool_events"][0]["status"], "ok")
        self.assertEqual(len(tool_events), 1)
        self.assertIsNone(turn["pending_action"])

        ev_types = [e["type"] for e in stream_events]
        self.assertIn("llm_start", ev_types)
        self.assertIn("llm_done", ev_types)
        self.assertIn("tool_start", ev_types)
        self.assertIn("tool_done", ev_types)
        self.assertIn("thinking_delta", ev_types)
        self.assertIn("content_delta", ev_types)

        idx_start = ev_types.index("llm_start")
        idx_done1 = ev_types.index("llm_done")
        idx_tstart = ev_types.index("tool_start")
        idx_tdone = ev_types.index("tool_done")
        idx_cdelta = ev_types.index("content_delta")
        self.assertLess(idx_start, idx_done1)
        self.assertLess(idx_done1, idx_tstart)
        self.assertLess(idx_tstart, idx_tdone)
        self.assertLess(idx_tdone, idx_cdelta)

        thinking_joined = "".join(e["delta"] for e in stream_events if e["type"] == "thinking_delta")
        content_joined = "".join(e["delta"] for e in stream_events if e["type"] == "content_delta")
        self.assertEqual(thinking_joined, "plan interne")
        self.assertEqual(content_joined, "Voici les clients demo trouvés.")

        self.assertEqual(turn["metrics"]["llm_steps"], 2)
        self.assertEqual(turn["metrics"]["eval_tokens"], 50)
        self.assertEqual(turn["metrics"]["tok_per_s"], 15.0)
        self.assertGreaterEqual(turn["metrics"]["total_elapsed_s"], 0.0)

    def test_agent_stops_write_for_human_confirmation(self) -> None:
        resp_write = _make_ollama_stream_response(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "suivi_arbitrage",
                                    "arguments": {"client": "BERNARD Anne", "save": True},
                                }
                            }
                        ],
                    },
                    "done": True,
                }
            ]
        )
        resp_final = _make_ollama_stream_response(
            [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Veuillez confirmer l'arbitrage via le bouton dédié.",
                        "tool_calls": [],
                    },
                    "done": True,
                }
            ]
        )

        with patch("local_llm_client.requests.post", side_effect=[resp_write, resp_final]):
            turn = local_llm_client.run_agent_turn(
                backend="ollama",
                base_url="http://127.0.0.1:11434",
                model="qwen3.5:9b",
                history_messages=[],
                user_text="Enregistre un arbitrage",
                demo_mode=True,
            )

        self.assertIsNotNone(turn["pending_action"])
        self.assertFalse(turn["pending_action"]["resolved"])
        self.assertEqual(turn["pending_action"]["tool_name"], "suivi_arbitrage")
        self.assertEqual(turn["tool_events"][0]["status"], "confirmation_required")

    def test_openai_local_sse_streaming_tool_calls_and_content(self) -> None:
        sse_lines = [
            'data: {"choices":[{"delta":{"reasoning_content":"vérification "}}]}'.encode("utf-8"),
            'data: {"choices":[{"delta":{"content":"Complète : 529 035,55 € — "}}]}'.encode("utf-8"),
            'data: {"choices":[{"delta":{"content":"Zoé N°1"}}]}'.encode("utf-8"),
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_abc","function":{"name":"suivi_","arguments":"{\\"search\\": "}}]}}]}'.encode("utf-8"),
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"clients","arguments":"\\"MARTIN\\"}"}}]}}]}'.encode("utf-8"),
            b'data: {"usage":{"prompt_tokens":80,"completion_tokens":12}}',
            b"data: [DONE]",
        ]
        events = []
        with patch("local_llm_client.requests.post", return_value=_make_sse_response(sse_lines)):
            res = local_llm_client._chat_openai_local(
                "http://127.0.0.1:1234/v1",
                "qwen3.5-9b-mlx",
                [{"role": "user", "content": "Cherche MARTIN"}],
                [],
                stream=True,
                step=1,
                on_event=events.append,
            )

        self.assertEqual(res["content"], "Complète : 529 035,55 € — Zoé N°1")
        self.assertEqual(res["thinking"], "vérification")
        self.assertEqual(len(res["tool_calls"]), 1)
        self.assertEqual(res["tool_calls"][0]["id"], "call_abc")
        self.assertEqual(res["tool_calls"][0]["name"], "suivi_clients")
        self.assertEqual(res["tool_calls"][0]["arguments"], {"search": "MARTIN"})
        self.assertEqual(res["metrics"]["prompt_tokens"], 80)
        self.assertEqual(res["metrics"]["eval_tokens"], 12)
        ev_types = [e["type"] for e in events]
        self.assertIn("thinking_delta", ev_types)
        self.assertIn("content_delta", ev_types)

    def test_json_excluded_from_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            json_file = Path(tmp) / "listes_fonds_types.json"
            pdf_file = Path(tmp) / "fiche.pdf"
            json_file.write_text("[]", encoding="utf-8")
            pdf_file.write_bytes(b"%PDF-1.4")
            found = suivi_local_tools._extract_artifacts(
                {"path": str(json_file), "fiche_conseil_pdf": str(pdf_file)}
            )
            self.assertNotIn(str(json_file.resolve()), found)
            self.assertIn(str(pdf_file.resolve()), found)

    def test_http_error_extracts_json_message(self) -> None:
        import requests

        resp = MagicMock()
        resp.status_code = 400
        resp.json.return_value = {"error": {"message": "Insufficient system resources"}}
        with self.assertRaises(requests.HTTPError) as ctx:
            local_llm_client._raise_for_status_with_detail(resp)
        self.assertIn("Insufficient system resources", str(ctx.exception))
        self.assertIn("HTTP 400", str(ctx.exception))

    def test_thinking_circuit_breaker_stops_infinite_stream(self) -> None:
        long_chunk = json.dumps(
            {"choices": [{"delta": {"reasoning_content": "réflexion " * 600}}]},
            ensure_ascii=False,
        )
        sse_lines = [
            f"data: {long_chunk}".encode("utf-8"),
            b'data: {"choices":[{"delta":{"reasoning_content":"ne doit pas etre lu"}}]}',
            b"data: [DONE]",
        ]
        mock_resp = _make_sse_response(sse_lines)
        with patch("local_llm_client.requests.post", return_value=mock_resp):
            res = local_llm_client._chat_openai_local(
                "http://127.0.0.1:1234/v1",
                "qwen3.5-9b-mlx",
                [{"role": "user", "content": "Test boucle"}],
                [],
                stream=True,
                max_tokens=2048,
                max_thinking_chars=4500,
            )
        self.assertTrue(res["metrics"]["thinking_truncated"])
        self.assertEqual(res["content"], "")
        self.assertNotIn("ne doit pas etre lu", res["thinking"])
        mock_resp.close.assert_called_once()


class TestMcpStdioServer(unittest.TestCase):
    def test_mcp_protocol_and_write_token(self) -> None:
        requests_lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "suivi_clients", "arguments": {}}}),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "suivi_arbitrage", "arguments": {"client": "BERNARD Anne", "save": True}},
                }
            ),
        ]
        proc = subprocess.run(
            [sys.executable, str(APP_DIR / "mcp_suivi_av_per.py"), "--demo"],
            input="\n".join(requests_lines) + "\n",
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(APP_DIR),
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(responses), 4, f"4 réponses attendues (notification ignorée), reçu : {responses}")

        by_id = {r["id"]: r for r in responses}
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], mcp_suivi_av_per.SERVER_NAME)
        instructions = by_id[1]["result"].get("instructions") or ""
        self.assertIn("suivi_clients", instructions)
        self.assertIn("suivi_contrats_par_fonds", instructions)
        self.assertEqual(len(by_id[2]["result"]["tools"]), 19)
        self.assertEqual(len(by_id[2]["result"]["tools"]), len(suivi_local_tools.TOOL_SPECS))

        clients_res = by_id[3]["result"]
        self.assertFalse(clients_res["isError"])
        self.assertIn("nb_clients", clients_res["content"][0]["text"])

        write_res = by_id[4]["result"]
        self.assertFalse(write_res["isError"])
        write_text = write_res["content"][0]["text"]
        self.assertIn("CONFIRMATION HUMAINE REQUISE", write_text)
        self.assertRegex(write_text, r"CONF-[0-9A-F]{6}")

    def test_mcp_compact_mode_3_tools_and_write_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "fc_vp_compact.pdf"
            requests_lines = [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "suivi_consulter", "arguments": {"action": "clients", "enveloppe": "PER"}},
                    }
                ),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {"name": "suivi_listes", "arguments": {"action": "list"}},
                    }
                ),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {
                            "name": "suivi_operation",
                            "arguments": {"action": "arbitrage", "client": "BERNARD Anne", "save": True},
                        },
                    }
                ),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 6,
                        "method": "tools/call",
                        "params": {
                            "name": "suivi_operation",
                            "arguments": {
                                "action": "versement_programme",
                                "client": "anne bernard",
                                "montant": 250,
                                "liste_type": "xpro_2026_versements_programmes",
                                "profil": "dynamique",
                                "fiche_conseil_pdf": str(pdf_path),
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 7,
                        "method": "tools/call",
                        "params": {
                            "name": "suivi_operation",
                            "arguments": {
                                "action": "versement",
                                "client": "anne bernard",
                                "montant": 4000,
                                "frais": 2.4,
                                "liste_type": "xpro_2026_versements_complementaires",
                            },
                        },
                    }
                ),
            ]
            proc = subprocess.run(
                [sys.executable, str(APP_DIR / "mcp_suivi_av_per.py"), "--demo", "--compact"],
                input="\n".join(requests_lines) + "\n",
                capture_output=True,
                text=True,
                timeout=60,
                cwd=str(APP_DIR),
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            self.assertEqual(len(responses), 7)
            by_id = {r["id"]: r for r in responses}

            instructions = by_id[1]["result"].get("instructions") or ""
            for tool_name in ("suivi_consulter", "suivi_listes", "suivi_operation"):
                self.assertIn(tool_name, instructions)

            tools = by_id[2]["result"]["tools"]
            self.assertEqual(len(tools), 3)
            self.assertEqual({t["name"] for t in tools}, {"suivi_consulter", "suivi_listes", "suivi_operation"})
            op_props = next(t for t in tools if t["name"] == "suivi_operation")["inputSchema"]["properties"]
            self.assertIn("frais", op_props)

            self.assertFalse(by_id[3]["result"]["isError"])
            self.assertIn("PER", by_id[3]["result"]["content"][0]["text"])

            self.assertFalse(by_id[4]["result"]["isError"])
            self.assertIn("xpro_2026_versements_complementaires", by_id[4]["result"]["content"][0]["text"])

            write_res = by_id[5]["result"]
            self.assertFalse(write_res["isError"])
            self.assertIn("CONFIRMATION HUMAINE REQUISE", write_res["content"][0]["text"])
            self.assertRegex(write_res["content"][0]["text"], r"CONF-[0-9A-F]{6}")

            vp_res = by_id[6]["result"]
            self.assertFalse(vp_res["isError"], msg=vp_res["content"][0]["text"])
            self.assertTrue(pdf_path.is_file(), "PDF Fiche Conseil VP compact non généré")
            self.assertGreater(pdf_path.stat().st_size, 10_000)

            vc_res = by_id[7]["result"]
            self.assertFalse(vc_res["isError"], msg=vc_res["content"][0]["text"])
            self.assertIn("2.4", vc_res["content"][0]["text"])

    def test_bionic_skill_is_in_sync_with_mcp(self) -> None:
        skill_path = mcp_suivi_av_per.DEFAULT_BIONIC_SKILL_PATH
        self.assertTrue(skill_path.is_file(), f"Skill Bionic introuvable : {skill_path}")

        expected = mcp_suivi_av_per.render_bionic_skill_markdown()
        actual = skill_path.read_text(encoding="utf-8")
        self.assertEqual(actual, expected, "SKILL.md désynchronisé : relancez mcp_suivi_av_per.py --export-skill")

        for tool_name in ("suivi_consulter", "suivi_listes", "suivi_operation"):
            self.assertIn(tool_name, actual)
        for act in mcp_suivi_av_per._CONSULT_ACTION_MAP:
            self.assertIn(f"`{act}`", actual)
        for act in mcp_suivi_av_per._LISTES_ACTIONS:
            self.assertIn(f"`{act}`", actual)
        for act in mcp_suivi_av_per._OPERATION_ACTION_MAP:
            self.assertIn(f"`{act}`", actual)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_skill = Path(tmp) / "SKILL.md"
            proc = subprocess.run(
                [sys.executable, str(APP_DIR / "mcp_suivi_av_per.py"), "--export-skill", str(tmp_skill)],
                capture_output=True,
                text=True,
                timeout=15,
                cwd=str(APP_DIR),
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertTrue(tmp_skill.is_file())
            self.assertEqual(tmp_skill.read_text(encoding="utf-8"), expected)


class TestGeminiHybridMode(unittest.TestCase):
    def test_gemini_model_filter_excludes_non_chat_models(self) -> None:
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "models": [
                {"name": "models/gemini-3.5-transcribe", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-2.5-flash-image", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-live-1", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-4-live-translate", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-omni-1.2-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-embedding-001", "supportedGenerationMethods": ["embedContent"]},
                {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
            ]
        }
        with patch("local_llm_client.requests.get", return_value=mock_resp):
            info = local_llm_client.check_gemini_hybrid_health(api_key="FAKE_KEY")
        self.assertTrue(info["ok"])
        models = info["models"]
        for excluded in (
            "gemini-3.5-transcribe",
            "gemini-2.5-flash-image",
            "gemini-live-1",
            "gemini-4-live-translate",
            "gemini-omni-1.2-flash",
            "gemini-embedding-001",
        ):
            self.assertNotIn(excluded, models)
        self.assertEqual(models[0], "gemini-2.5-flash")
        self.assertEqual(info["recommended"], "gemini-2.5-flash")
        self.assertIn("gemini-2.5-pro", models)
        self.assertIn("gemini-3.8-flash", models)

    def test_probe_accessible_gemini_models_filters_quota_zero_and_400(self) -> None:
        def _fake_post(url: str, **kwargs):
            resp = MagicMock()
            resp.close.return_value = None
            if "gemini-2.5-flash:" in url or "gemini-3.8-flash:" in url:
                resp.status_code = 200
            elif "gemini-4-neon:" in url:
                resp.status_code = 429
                resp.json.return_value = {"error": {"message": "Quota exceeded, limit: 0"}}
            else:
                resp.status_code = 400
                resp.json.return_value = {"error": {"message": "Multiturn chat is not enabled"}}
            return resp

        candidates = ["gemini-2.5-flash", "gemini-4-neon", "gemini-3.8-flash", "gemini-bad"]
        with patch("local_llm_client.requests.post", side_effect=_fake_post):
            res = local_llm_client.probe_accessible_gemini_models(candidates, api_key="FAKE_KEY")
        self.assertTrue(res["ok"])
        self.assertEqual(res["tested_count"], 4)
        self.assertEqual(res["accessible"], ["gemini-2.5-flash", "gemini-3.8-flash"])
        self.assertIn("gemini-4-neon", res["blocked"])
        self.assertIn("gemini-bad", res["blocked"])
        self.assertIn("429", res["blocked"]["gemini-4-neon"])

    def test_validate_gemini_cloud_url_and_localhost_isolation(self) -> None:
        self.assertEqual(
            local_llm_client.validate_gemini_cloud_url("https://generativelanguage.googleapis.com/v1beta/"),
            "https://generativelanguage.googleapis.com/v1beta",
        )
        for bad in (
            "http://generativelanguage.googleapis.com/v1beta",
            "https://api.openai.com/v1",
            "https://evil.generativelanguage.googleapis.com.example.com/v1beta",
            "https://user:pass@generativelanguage.googleapis.com/v1beta",
        ):
            with self.subTest(gemini_bad_url=bad):
                with self.assertRaises(ValueError):
                    local_llm_client.validate_gemini_cloud_url(bad)

        with self.assertRaises(ValueError):
            local_llm_client.validate_localhost_url("https://generativelanguage.googleapis.com/v1beta")

    def test_hybrid_privacy_gateway_pseudonymize_deanonymize_and_stream(self) -> None:
        gw = hybrid_privacy_gateway.HybridPrivacyGateway(demo_mode=True)
        self.assertGreater(gw.clients_count, 0)
        self.assertGreater(gw.contracts_count, 0)

        bernard_code = gw.vault.clients["BERNARD Anne"]
        zoe_code = gw.vault.clients["MARTINEZ Zoé"]
        sample_ctr_real = next(iter(gw.vault.contracts.keys()))
        sample_ctr_code = gw.vault.contracts[sample_ctr_real]

        raw_text = (
            f"Dossier anne bernard et BERNARD Anne (et zoe martinez), "
            f"contrat {sample_ctr_real}, ISIN FR0010135103, "
            "email test.client@example.fr, tel 06 12 34 56 78, "
            "IBAN FR76 3000 6000 0112 3456 7890 189, "
            "NIR 1 85 05 75 114 234 56."
        )
        masked, stats = gw.pseudonymize_text(raw_text)
        self.assertNotIn("bernard", masked.lower())
        self.assertNotIn("martinez", masked.lower())
        self.assertNotIn(sample_ctr_real, masked)
        self.assertNotIn("test.client@example.fr", masked)
        self.assertNotIn("06 12 34 56 78", masked)
        self.assertNotIn("FR76 3000 6000", masked)
        self.assertNotIn("1 85 05 75 114", masked)
        # Code ISIN jamais altéré
        self.assertIn("FR0010135103", masked)
        self.assertIn(bernard_code, masked)
        self.assertIn(zoe_code, masked)
        self.assertIn(sample_ctr_code, masked)
        self.assertIn("[EMAIL_MASQUE]", masked)
        self.assertIn("[TEL_MASQUE]", masked)
        self.assertIn("[IBAN_MASQUE]", masked)
        self.assertIn("[NIR_MASQUE]", masked)
        self.assertGreaterEqual(stats["clients_masked"], 2)
        self.assertGreaterEqual(stats["contracts_masked"], 1)
        self.assertGreaterEqual(stats["patterns_masked"], 4)
        self.assertGreaterEqual(stats["total_replacements"], 7)

        # Codes supports / ISIN alphanumériques jamais corrompus, vrais ID/téléphones masqués
        code_text = (
            "Codes supports : SUR000001234, FR0000012345, FR0123456789 ; "
            "ID personne 000000123456 ; tel 0612345678."
        )
        masked_codes, _ = gw.pseudonymize_text(code_text)
        self.assertIn("SUR000001234", masked_codes)
        self.assertIn("FR0000012345", masked_codes)
        self.assertIn("FR0123456789", masked_codes)
        self.assertIn("[ID_PERSONNE_MASQUE]", masked_codes)
        self.assertNotIn("000000123456", masked_codes)
        self.assertIn("[TEL_MASQUE]", masked_codes)
        self.assertNotIn("0612345678", masked_codes)

        # Dé-pseudonymisation
        deanon = gw.deanonymize_text(f"Client {bernard_code} — contrat {sample_ctr_code} — inconnu CLIENT_999")
        self.assertIn("BERNARD Anne", deanon)
        self.assertIn("CLIENT_999", deanon)
        self.assertNotIn(bernard_code, deanon)
        self.assertNotIn(sample_ctr_code, deanon)

        # Streaming chunké arbitrairement
        flt = hybrid_privacy_gateway.DeanonymizeStreamFilter(gw)
        chunks = [
            "Voici ",
            bernard_code[:3],
            bernard_code[3:7],
            bernard_code[7:],
            " et son contrat ",
            sample_ctr_code[:2],
            sample_ctr_code[2:],
            ".",
        ]
        out = "".join(flt.feed(ch) for ch in chunks) + flt.flush()
        self.assertIn("BERNARD Anne", out)
        self.assertNotIn(bernard_code, out)
        self.assertNotIn(sample_ctr_code, out)
        self.assertTrue(out.endswith("."))

        # Résolution d'un fichier PDF dont le nom réel contient un nom client
        with tempfile.TemporaryDirectory() as tmp:
            real_pdf = Path(tmp) / "Fiche_AV_BERNARD_Anne_2026.pdf"
            real_pdf.write_bytes(b"%PDF-1.4\n%demo")
            masked_path = gw.vault.anonymize_text(str(real_pdf))
            self.assertNotIn("bernard", masked_path.lower())
            resolved = gw.resolve_local_artifact_path(masked_path)
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved, real_pdf.resolve())

    def test_contrats_par_fonds_demo_anonymize(self) -> None:
        from data_loader import load_suivi_dataset, to_numeric_amount

        dataset = load_suivi_dataset(demo_mode=True, include_history=False)
        df_alloc = dataset["df_allocations"]
        enc = to_numeric_amount(df_alloc["Encours en €"]).fillna(0.0)
        sample_row = df_alloc[enc > 0].iloc[0]
        support_name = str(sample_row["Support"]).strip()
        query = support_name.lower().replace("é", "e").replace("è", "e").replace("ê", "e").replace("à", "a")

        real_vault_path = Path(APP_DIR) / "defaults" / "anonymize_vault.json"
        before_mtime = real_vault_path.stat().st_mtime if real_vault_path.exists() else None

        res = suivi_local_tools.execute_tool(
            "suivi_contrats_par_fonds",
            {"query": query},
            demo_mode=True,
            anonymize=True,
            conversation_id="unit_hybrid_cpf",
        )
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["raw_result"].get("anonymized"))
        self.assertIn("CLIENT_", res["llm_summary"])
        self.assertIn("CTR_", res["llm_summary"])

        after_mtime = real_vault_path.stat().st_mtime if real_vault_path.exists() else None
        self.assertEqual(before_mtime, after_mtime, "Le coffre réel ne doit jamais être modifié en mode démo")

    def test_gemini_hybrid_end_to_end_fiche_conseil_no_pii_leak(self) -> None:
        gw = hybrid_privacy_gateway.HybridPrivacyGateway(demo_mode=True)
        bernard_code = gw.vault.clients["BERNARD Anne"]
        from data_loader import load_suivi_dataset

        ds = load_suivi_dataset(demo_mode=True, include_history=False)
        df_c = ds.get("df_contrats_raw")
        if df_c is None or df_c.empty:
            df_c = ds["df_contrats"]
        bernard_rows = df_c[df_c["Titulaire(s)"].astype(str).str.contains("BERNARD", case=False, na=False)]
        real_ctr_nums = [
            str(v).strip()
            for v in bernard_rows["N° de contrat"].dropna().tolist()
            if str(v).strip()
        ]
        self.assertTrue(real_ctr_nums, "Contrat démo de BERNARD Anne introuvable")

        sig_token = "SIG_EXACT_ROUNDTRIP_12345"
        resp_step1 = _make_sse_response(
            [
                (
                    "data: "
                    + json.dumps(
                        {
                            "candidates": [
                                {
                                    "content": {
                                        "parts": [
                                            {"thought": True, "text": "Appel arbitrage démo."},
                                            {
                                                "functionCall": {
                                                    "name": "suivi_arbitrage",
                                                    "args": {
                                                        "client": bernard_code,
                                                        "desinvest_all": True,
                                                        "liste_type": "xpro_2026_versements_complementaires",
                                                        "fiche_conseil_pdf": "auto",
                                                        "profil": "Equilibre",
                                                    },
                                                },
                                                "thoughtSignature": sig_token,
                                            },
                                        ]
                                    }
                                }
                            ],
                            "usageMetadata": {"promptTokenCount": 250, "candidatesTokenCount": 40},
                        },
                        ensure_ascii=False,
                    )
                ).encode("utf-8"),
            ]
        )
        resp_step2 = _make_sse_response(
            [
                (
                    "data: "
                    + json.dumps(
                        {
                            "candidates": [
                                {
                                    "content": {
                                        "parts": [
                                            {
                                                "text": f"La fiche conseil arbitrage pour {bernard_code} a été générée."
                                            }
                                        ]
                                    }
                                }
                            ],
                            "usageMetadata": {"promptTokenCount": 400, "candidatesTokenCount": 25},
                        },
                        ensure_ascii=False,
                    )
                ).encode("utf-8"),
            ]
        )

        captured_payloads: list[dict] = []
        captured_headers: list[dict] = []

        def _fake_post(url: str, **kwargs):
            self.assertIn("generativelanguage.googleapis.com", url)
            self.assertNotIn("?key=", url)
            captured_headers.append(dict(kwargs.get("headers") or {}))
            captured_payloads.append(kwargs.get("json") or {})
            return resp_step1 if len(captured_payloads) == 1 else resp_step2

        created_artifacts: list[str] = []
        try:
            with patch("local_llm_client.requests.post", side_effect=_fake_post):
                turn = local_llm_client.run_agent_turn(
                    backend="gemini_hybrid",
                    base_url=local_llm_client.GEMINI_API_BASE_URL,
                    model="gemini-3.8-flash",
                    history_messages=[],
                    user_text="Génère la fiche conseil arbitrage pour anne bernard en liste xpro.",
                    demo_mode=True,
                    api_key="TEST_FAKE_KEY_NEVER_LOGGED",
                    gateway=gw,
                    stream=True,
                )
            created_artifacts = list(turn.get("artifacts") or [])

            self.assertEqual(len(captured_payloads), 2)
            # Clé API transmise uniquement par header
            for hdrs in captured_headers:
                self.assertEqual(hdrs.get("x-goog-api-key"), "TEST_FAKE_KEY_NEVER_LOGGED")

            # Zéro fuite nominative dans TOUS les payloads JSON envoyés à Gemini
            for idx, body in enumerate(captured_payloads):
                serialized = json.dumps(body, ensure_ascii=False)
                self.assertNotIn("bernard", serialized.lower(), f"Fuite 'bernard' dans requête {idx + 1}")
                self.assertIsNone(
                    re.search(r"\banne\b", serialized, re.IGNORECASE),
                    f"Fuite 'anne' dans requête {idx + 1}",
                )
                for ctr_num in real_ctr_nums:
                    self.assertNotIn(ctr_num, serialized, f"Fuite contrat {ctr_num} dans requête {idx + 1}")

            # Vérifie que thoughtSignature du tour 1 est renvoyé intact dans le tour 2
            contents_step2 = captured_payloads[1].get("contents") or []
            model_turns = [c for c in contents_step2 if c.get("role") == "model"]
            self.assertTrue(model_turns)
            fc_parts = [p for p in model_turns[-1].get("parts") or [] if "functionCall" in p]
            self.assertEqual(len(fc_parts), 1)
            self.assertEqual(fc_parts[0].get("thoughtSignature"), sig_token)

            # Le vrai PDF nominatif existe bien sur disque et est retourné localement
            self.assertTrue(created_artifacts, "Au moins un PDF nominatif attendu dans turn['artifacts']")
            pdf_paths = [Path(p) for p in created_artifacts if p.lower().endswith(".pdf")]
            self.assertTrue(pdf_paths, "Un fichier .pdf est attendu")
            for p in pdf_paths:
                self.assertTrue(p.is_file(), f"PDF introuvable : {p}")
                self.assertGreater(p.stat().st_size, 10_000)

            # Réponse finale dé-pseudonymisée localement
            self.assertIn("BERNARD Anne", turn["content"])
            self.assertNotIn(bernard_code, turn["content"])

            # Rapport de confidentialité présent et exempt de PII
            rep = turn.get("privacy_report") or {}
            self.assertGreaterEqual(rep.get("total_replacements", 0), 1)
            self.assertIn("skill_loaded", rep)
            self.assertNotIn("bernard", str(rep.get("anonymized_prompt") or "").lower())
            self.assertIsNone(
                re.search(r"\banne\b", str(rep.get("anonymized_prompt") or ""), re.IGNORECASE)
            )
            if rep.get("skill_loaded"):
                sys_inst_text = json.dumps(captured_payloads[0].get("systemInstruction") or {}, ensure_ascii=False)
                self.assertIn("Guide métier complet (suivi-av-per SKILL.md)", sys_inst_text)
                self.assertNotIn(str(Path.home()), sys_inst_text)
        finally:
            for art in created_artifacts:
                try:
                    p = Path(art)
                    if p.is_file() and "demo" in p.name.lower() or "bernard" in p.name.lower():
                        p.unlink(missing_ok=True)
                except OSError:
                    pass

    def test_load_hybrid_system_prompt_injects_skill_and_strips_home_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skill_file = Path(tmp) / "SKILL.md"
            home_str = str(Path.home())
            skill_file.write_text(
                "---\n"
                "name: suivi-av-per\n"
                "description: Test skill\n"
                "---\n\n"
                "# Guide Test\n"
                f"Chemin projet : {home_str}/Documents/projet\n"
                "Règle métier spécifique APICIL : compartiment VLIB.\n",
                encoding="utf-8",
            )
            prompt, loaded = suivi_local_tools.load_hybrid_system_prompt(skill_path=skill_file)
            self.assertTrue(loaded)
            self.assertIn(suivi_local_tools.SYSTEM_PROMPT_HYBRID, prompt)
            self.assertNotIn("description: Test skill", prompt)
            self.assertIn("Règle métier spécifique APICIL : compartiment VLIB.", prompt)
            self.assertIn("~/Documents/projet", prompt)
            self.assertNotIn(home_str, prompt)

            missing_prompt, missing_loaded = suivi_local_tools.load_hybrid_system_prompt(
                skill_path=Path(tmp) / "absent_SKILL.md"
            )
            self.assertFalse(missing_loaded)
            self.assertEqual(missing_prompt, suivi_local_tools.SYSTEM_PROMPT_HYBRID)

    def test_antigravity_cli_agent_turn_end_to_end_isolated_no_pii(self) -> None:
        import os
        import subprocess as _sp
        import contract_ai_advisor

        gw = hybrid_privacy_gateway.HybridPrivacyGateway(demo_mode=True)
        bernard_code = gw.vault.clients["BERNARD Anne"]
        calls_seen: list[dict] = []
        real_run = _sp.run

        def _fake_run(cmd, **kwargs):
            if not cmd or str(cmd[0]) != "/usr/local/bin/agy":
                return real_run(cmd, **kwargs)
            cwd_p = Path(kwargs["cwd"])
            calls_seen.append(
                {
                    "cmd": list(cmd),
                    "cwd": cwd_p,
                    "cwd_entries": list(cwd_p.iterdir()),
                    "env": dict(kwargs.get("env") or {}),
                }
            )
            if len(calls_seen) == 1:
                text_out = (
                    "```json_tool_calls\n"
                    + json.dumps(
                        [{"name": "suivi_clients", "arguments": {"search": bernard_code}}],
                        ensure_ascii=False,
                    )
                    + "\n```"
                )
            else:
                text_out = f"Voici la synthèse des contrats de {bernard_code}."
            proc = MagicMock()
            proc.returncode = 0
            proc.stderr = ""
            proc.stdout = json.dumps(
                {
                    "conversation_id": f"conv-agy-{len(calls_seen)}",
                    "status": "SUCCESS",
                    "response": text_out,
                    "duration_seconds": 1.25,
                    "usage": {"input_tokens": 1200, "output_tokens": 80},
                },
                ensure_ascii=False,
            )
            return proc

        with patch.dict(
            os.environ,
            {"ANTIGRAVITY_CSRF_TOKEN": "tok-secret", "ANTIGRAVITY_PROJECT_ID": "proj-secret"},
            clear=False,
        ), patch.object(
            contract_ai_advisor, "_resolve_agy_binary", return_value="/usr/local/bin/agy"
        ), patch.object(
            contract_ai_advisor.subprocess, "run", side_effect=_fake_run
        ):
            turn = local_llm_client.run_agent_turn(
                backend="antigravity_cli",
                base_url="antigravity-cli://local",
                model="gemini-4-hydrogen-low",
                history_messages=[],
                user_text="Liste les contrats de anne bernard",
                demo_mode=True,
                api_key=None,
                gateway=gw,
                stream=True,
            )

        self.assertEqual(len(calls_seen), 2)
        for idx, c in enumerate(calls_seen):
            self.assertIn("--sandbox", c["cmd"])
            self.assertIn("--disable-slash-commands", c["cmd"])
            self.assertEqual(c["cwd_entries"], [], f"cwd non vide à l'étape {idx + 1}")
            self.assertNotEqual(c["cwd"].resolve(), Path(APP_DIR).resolve())
            self.assertFalse(c["cwd"].exists(), f"cwd temporaire non supprimé à l'étape {idx + 1}")
            self.assertNotIn("ANTIGRAVITY_CSRF_TOKEN", c["env"])
            self.assertNotIn("ANTIGRAVITY_PROJECT_ID", c["env"])
            prompt_args = [a for a in c["cmd"] if a.startswith("--print=")]
            self.assertEqual(len(prompt_args), 1)
            self.assertNotIn("bernard", prompt_args[0].lower(), f"Fuite 'bernard' étape {idx + 1}")
            self.assertIsNone(re.search(r"\banne\b", prompt_args[0], re.IGNORECASE), f"Fuite 'anne' étape {idx + 1}")

        self.assertEqual(len(turn.get("tool_events") or []), 1)
        self.assertEqual(turn["tool_events"][0]["tool_name"], "suivi_clients")
        self.assertEqual(turn["tool_events"][0]["status"], "ok")
        self.assertIn("BERNARD Anne", turn["content"])
        self.assertNotIn(bernard_code, turn["content"])
        rep = turn.get("privacy_report") or {}
        self.assertEqual(rep.get("mode"), "antigravity_cli")
        self.assertEqual(rep.get("tools_sent_count"), 1)
        self.assertGreaterEqual(int(rep.get("tools_client_tokens") or 0), 1)
        self.assertGreaterEqual(int(rep.get("response_client_tokens_restored") or 0), 1)
        self.assertGreaterEqual(int(rep.get("total_pseudonyms_exchanged") or 0), 2)
        tool_payloads = rep.get("tool_payloads_sent") or []
        self.assertEqual(len(tool_payloads), 1)
        self.assertEqual(tool_payloads[0]["tool_name"], "suivi_clients")
        self.assertNotIn("bernard", str(tool_payloads[0]["payload_preview"]).lower())
        self.assertIsNone(re.search(r"\banne\b", str(tool_payloads[0]["payload_preview"]), re.IGNORECASE))
        reply_prev = str(rep.get("anonymized_reply_preview") or "")
        self.assertIn(bernard_code, reply_prev)
        self.assertNotIn("bernard", reply_prev.lower())

    def test_conversation_store_pin_migration_and_ordering(self) -> None:
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy_pin.db"
            with sqlite3.connect(str(db_path)) as conn:
                conn.executescript(
                    """
                    CREATE TABLE conversations (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        backend TEXT,
                        model TEXT,
                        demo_mode INTEGER DEFAULT 0
                    );
                    INSERT INTO conversations (id, title, created_at, updated_at, backend, model, demo_mode)
                    VALUES ('c_old', 'Ancienne discussion', '2026-01-01T10:00:00', '2026-01-01T10:00:00', 'ollama', 'qwen3.5:9b', 1);
                    INSERT INTO conversations (id, title, created_at, updated_at, backend, model, demo_mode)
                    VALUES ('c_new', 'Nouvelle discussion', '2026-01-02T10:00:00', '2026-01-02T10:00:00', 'ollama', 'qwen3.5:9b', 1);
                    """
                )

            store = local_llm_client.ConversationStore(db_path=db_path)
            before = store.list_conversations()
            self.assertEqual([c["id"] for c in before], ["c_new", "c_old"])

            self.assertTrue(store.toggle_pin_conversation("c_old"))
            after_pin = store.list_conversations()
            self.assertEqual([c["id"] for c in after_pin], ["c_old", "c_new"])
            self.assertEqual(int(after_pin[0]["pinned"]), 1)

            # Recherche respectant aussi l'épinglage
            searched = store.list_conversations(search="discussion")
            self.assertEqual([c["id"] for c in searched], ["c_old", "c_new"])

            self.assertFalse(store.toggle_pin_conversation("c_old"))
            after_unpin = store.list_conversations()
            self.assertEqual([c["id"] for c in after_unpin], ["c_new", "c_old"])

    def test_conversation_store_privacy_report_migration(self) -> None:
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy_assistant.db"
            # Créer une ancienne base sans la colonne privacy_report_json
            with sqlite3.connect(str(db_path)) as conn:
                conn.executescript(
                    """
                    CREATE TABLE conversations (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        backend TEXT,
                        model TEXT,
                        demo_mode INTEGER DEFAULT 0
                    );
                    CREATE TABLE messages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        conversation_id TEXT NOT NULL,
                        role TEXT NOT NULL,
                        content TEXT NOT NULL,
                        tool_events_json TEXT,
                        charts_json TEXT,
                        artifacts_json TEXT,
                        pending_action_json TEXT,
                        otp_request_json TEXT,
                        created_at TEXT NOT NULL,
                        FOREIGN KEY(conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                    );
                    """
                )

            store = local_llm_client.ConversationStore(db_path=db_path)
            conv_id = store.create_conversation(title="Migration hybride", backend="gemini_hybrid", model="gemini-3.8-flash")
            report = {
                "mode": "gemini_hybrid",
                "anonymized_prompt": "Synthèse pour CLIENT_001",
                "clients_masked": 1,
                "contracts_masked": 0,
                "patterns_masked": 0,
                "total_replacements": 1,
            }
            store.add_message(conv_id, "assistant", "Synthèse pour BERNARD Anne", privacy_report=report)
            msgs = store.get_messages(conv_id)
            self.assertEqual(len(msgs), 1)
            self.assertEqual(msgs[0]["privacy_report"], report)


class TestContractAiAdvisor(unittest.TestCase):
    def test_analyse_360_demo_anonymized_no_pii(self) -> None:
        import contract_ai_advisor

        gw = hybrid_privacy_gateway.HybridPrivacyGateway(demo_mode=True)
        bernard_code = gw.vault.clients["BERNARD Anne"]
        real_ctr_nums = [
            num for num, code in gw.vault.contracts.items()
            if code in {
                str(r) for r in []
            }
        ]
        from data_loader import load_suivi_dataset

        ds = load_suivi_dataset(demo_mode=True, include_history=False)
        df_c = ds.get("df_contrats_raw")
        if df_c is None or df_c.empty:
            df_c = ds["df_contrats"]
        bernard_rows = df_c[df_c["Titulaire(s)"].astype(str).str.contains("BERNARD", case=False, na=False)]
        real_ctr_nums = [str(v).strip() for v in bernard_rows["N° de contrat"].dropna().tolist() if str(v).strip()]

        res = contract_ai_advisor.build_contract_360_dossier(
            client=bernard_code,
            demo_mode=True,
            anonymize=True,
            include_model_lists=True,
            gateway=gw,
        )
        self.assertTrue(res["anonymized"])
        dossier = res["dossier"]
        self.assertIn("contrat", dossier)
        self.assertIn("evolution_performance", dossier)
        self.assertIn("allocation_actuelle", dossier)
        self.assertIn("referentiel_cabinet", dossier)
        self.assertGreater(len(dossier["allocation_actuelle"]["lignes"]), 0)
        self.assertGreater(len(dossier["allocation_actuelle"]["repartition_classes"]), 0)
        self.assertGreaterEqual(dossier["referentiel_cabinet"]["nb_listes_compatibles"], 1)
        ref_cab = dossier["referentiel_cabinet"]
        self.assertIn("synthese_classes_modeles", ref_cab)
        self.assertTrue(ref_cab["synthese_classes_modeles"], "synthese_classes_modeles doit résumer l'allocation modèle")
        ref_ids = [ml.get("id") for ml in ref_cab["listes_types"]]
        self.assertIn("xpro_2026_versements_complementaires", ref_ids)
        self.assertNotIn("xpro_2026_versements_programmes", ref_ids)
        self.assertNotIn("roadshow_2026_cristalliance_evoluper", ref_ids)
        self.assertNotIn("roadshow_2026_selection_supports_slide_21", ref_ids)
        listes_fonds = [
            f
            for ml in ref_cab["listes_types"]
            for f in (ml.get("fonds") or [])
        ]
        self.assertTrue(
            all(str(f.get("classe") or "").strip() for f in listes_fonds),
            "Chaque support du référentiel cabinet doit renseigner sa classe",
        )
        self.assertTrue(listes_fonds, "Les listes types doivent contenir des supports")
        self.assertTrue(
            all(str(f.get("isin") or "").strip() and str(f.get("nom") or "").strip() for f in listes_fonds),
            "Chaque support des listes types doit avoir un ISIN et un nom non vides",
        )
        self.assertTrue(
            any(f.get("poids_cible_pct") is not None for f in listes_fonds),
            "Au moins un support des listes types doit avoir un poids_cible_pct renseigné",
        )
        all_statuts = [f.get("statut_eligibilite") for f in listes_fonds] + [
            ln.get("statut_eligibilite") for ln in dossier["allocation_actuelle"]["lignes"]
        ]
        self.assertIn(
            "ouvert",
            all_statuts,
            "Au moins un statut d'éligibilité doit être résolu à 'ouvert' (pas uniquement 'non_verifie')",
        )
        isin_names = (res.get("meta") or {}).get("isin_names") or {}
        self.assertIsInstance(isin_names, dict)
        self.assertGreater(len(isin_names), 0)
        self.assertTrue(
            any(contract_ai_advisor._is_meaningful_fund_name(nom, isin) for isin, nom in isin_names.items()),
            "meta['isin_names'] doit contenir des noms lisibles distincts des ISIN",
        )

        serialized = json.dumps(dossier, ensure_ascii=False)
        self.assertNotIn("bernard", serialized.lower())
        self.assertIsNone(re.search(r"\banne\b", serialized, re.IGNORECASE))
        for ctr_num in real_ctr_nums:
            self.assertNotIn(ctr_num, serialized)

        # Test via execute_tool("suivi_analyse_360")
        tool_res = suivi_local_tools.execute_tool(
            "suivi_analyse_360",
            {"client": "anne bernard"},
            demo_mode=True,
            anonymize=True,
            conversation_id="unit_analyse_360",
        )
        self.assertEqual(tool_res["status"], "ok", msg=tool_res.get("message") or tool_res["llm_summary"])
        self.assertNotIn("bernard", tool_res["llm_summary"].lower())
        self.assertIn("allocation_actuelle", tool_res["llm_summary"])

    def test_parse_and_validate_arbitrage_proposal(self) -> None:
        import contract_ai_advisor

        dossier = {
            "allocation_actuelle": {
                "lignes": [
                    {
                        "support": "Fonds A",
                        "isin": "FR0000000001",
                        "classe": "Actions",
                        "encours_eur": 10000.0,
                        "statut_eligibilite": "ouvert",
                    },
                    {
                        "support": "Fonds B",
                        "isin": "FR0000000002",
                        "classe": "Obligations",
                        "encours_eur": 5000.0,
                        "statut_eligibilite": "ouvert",
                    },
                ]
            },
            "referentiel_cabinet": {
                "listes_types": [
                    {
                        "id": "liste_test",
                        "nom": "Liste Test",
                        "fonds": [
                            {"isin": "FR0000000003", "nom": "Fonds C", "poids_cible_pct": 50.0, "statut_eligibilite": "ouvert"},
                        ],
                    }
                ]
            },
        }
        fake_reply = (
            "Analyse complète.\n\n"
            "```json_arbitrage\n"
            "{\n"
            '  "profil_cible": "Équilibré",\n'
            '  "synthese_arbitrage": "Alléger A vers B et C",\n'
            '  "desinvestissements": [\n'
            '    {"isin": "FR0000000001", "nom": "Fonds A", "pourcentage": 50},\n'
            '    {"isin": "FR9999999999", "nom": "Inconnu", "pourcentage": 20}\n'
            "  ],\n"
            '  "reinvestissements": [\n'
            '    {"isin": "FR0000000002", "nom": "Fonds B", "pourcentage": 30},\n'
            '    {"isin": "FR0000000003", "nom": "Fonds C", "pourcentage": 30},\n'
            '    {"isin": "FR8888888888", "nom": "ISIN Bidon", "pourcentage": 40}\n'
            "  ]\n"
            "}\n"
            "```\n"
        )
        # Simuler un support fermé via mock de get_fund_contract_status
        with patch.object(
            contract_ai_advisor,
            "get_fund_contract_status",
            side_effect=lambda isin, contrat_label="", eligibility_data=None, id_contrat=None: "ferme" if isin == "FR0000000002" else "ouvert",
        ):
            prop = contract_ai_advisor.parse_and_validate_arbitrage_proposal(
                fake_reply,
                dossier,
                contrat_nom="CRISTALLIANCE AVENIR",
            )
        self.assertIsNotNone(prop)
        self.assertEqual(len(prop["desinvestissements"]), 1)
        self.assertEqual(prop["desinvestissements"][0]["isin"], "FR0000000001")
        # Fonds B fermé + ISIN bidon exclus -> Fonds C renormalisé à 100.00 %
        self.assertEqual(len(prop["reinvestissements"]), 1)
        self.assertEqual(prop["reinvestissements"][0]["isin"], "FR0000000003")
        self.assertEqual(prop["reinvestissements"][0]["pourcentage"], 100.0)
        self.assertGreaterEqual(len(prop["warnings"]), 3)

    def test_request_gemini_contract_analysis_mocked_no_pii(self) -> None:
        import contract_ai_advisor

        gw = hybrid_privacy_gateway.HybridPrivacyGateway(demo_mode=True)
        bernard_code = gw.vault.clients["BERNARD Anne"]
        dossier_res = contract_ai_advisor.build_contract_360_dossier(
            client=bernard_code,
            demo_mode=True,
            anonymize=True,
            include_model_lists=True,
            gateway=gw,
        )
        held_line = next(
            ln
            for ln in dossier_res["dossier"]["allocation_actuelle"]["lignes"]
            if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", str(ln.get("isin") or ""))
        )
        held_isin = held_line["isin"]
        held_nom = held_line["support"]

        fake_reply_text = (
            f"### Synthèse pour {bernard_code}\n\n"
            "L'évolution est conforme au profil.\n\n"
            "```json_arbitrage\n"
            "{\n"
            '  "profil_cible": "Équilibré",\n'
            '  "synthese_arbitrage": "Rééquilibrage simple",\n'
            f'  "desinvestissements": [{{"isin": "{held_isin}", "nom": "{held_nom}", "pourcentage": 25, "justification": "Prise de bénéfices"}}],\n'
            f'  "reinvestissements": [{{"isin": "{held_isin}", "nom": "{held_nom}", "pourcentage": 100, "justification": "Maintien"}}]\n'
            "}\n"
            "```\n"
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": fake_reply_text}]}}],
            "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 120},
        }
        mock_resp.close.return_value = None

        captured_headers: list[dict] = []
        captured_payloads: list[dict] = []

        def _fake_post(url: str, **kwargs):
            self.assertIn("generativelanguage.googleapis.com", url)
            self.assertNotIn("?key=", url)
            captured_headers.append(dict(kwargs.get("headers") or {}))
            captured_payloads.append(kwargs.get("json") or {})
            return mock_resp

        with patch("local_llm_client.requests.post", side_effect=_fake_post):
            analysis = contract_ai_advisor.request_gemini_contract_analysis(
                dossier_res,
                mode="analyse_et_arbitrage",
                profil_cible="Équilibré",
                consigne="Vérifier la concentration pour anne bernard",
                model="gemini-2.5-flash",
                api_key="FAKE_KEY_TEST",
                gateway=gw,
            )

        self.assertEqual(len(captured_payloads), 1)
        self.assertEqual(captured_headers[0].get("x-goog-api-key"), "FAKE_KEY_TEST")
        serialized_req = json.dumps(captured_payloads[0], ensure_ascii=False)
        self.assertNotIn("bernard", serialized_req.lower())
        self.assertIsNone(re.search(r"\banne\b", serialized_req, re.IGNORECASE))

        # Consigne pseudonymisée présente dans systemInstruction ET rappelée après le bloc JSON
        sys_text = json.dumps(captured_payloads[0].get("systemInstruction") or {}, ensure_ascii=False)
        user_text = str(((captured_payloads[0].get("contents") or [{}])[0].get("parts") or [{}])[0].get("text") or "")
        expected_consigne = analysis.get("consigne") or ""
        self.assertTrue(expected_consigne)
        self.assertIn(bernard_code, expected_consigne)
        self.assertIn("CONTRAINTE IMPÉRATIVE DU CONSEILLER", sys_text)
        self.assertIn(expected_consigne, sys_text)
        json_end = user_text.rfind("```")
        reminder_pos = user_text.rfind("CHECKLIST FINALE OBLIGATOIRE")
        self.assertGreater(reminder_pos, json_end)
        self.assertIn(expected_consigne, user_text[reminder_pos:])

        # Aperçu du prompt exposé sans PII et avec JSON déporté
        sys_preview = str(analysis.get("system_prompt") or "")
        usr_preview = str(analysis.get("user_prompt_preview") or "")
        self.assertTrue(sys_preview)
        self.assertTrue(usr_preview)
        self.assertNotIn("bernard", sys_preview.lower())
        self.assertIsNone(re.search(r"\banne\b", sys_preview, re.IGNORECASE))
        self.assertNotIn("bernard", usr_preview.lower())
        self.assertIsNone(re.search(r"\banne\b", usr_preview, re.IGNORECASE))
        self.assertIn("[... JSON anonymisé affiché dans le volet dédié ci-dessous ...]", usr_preview)
        self.assertIn("CHECKLIST FINALE OBLIGATOIRE", usr_preview)
        self.assertIn(expected_consigne, usr_preview)

        # Markdown dé-pseudonymisé et bloc json_arbitrage nettoyé
        self.assertIn("BERNARD Anne", analysis["markdown"])
        self.assertNotIn(bernard_code, analysis["markdown"])
        self.assertNotIn("```json_arbitrage", analysis["markdown"])
        self.assertIsNotNone(analysis["proposal"])
        self.assertEqual(analysis["proposal"]["reinvestissements"][0]["pourcentage"], 100.0)

    def test_resolve_fund_names_in_proposal_and_markdown(self) -> None:
        import contract_ai_advisor

        fund_isin = "FR001400KAV4"
        fund_name = "Carmignac Credit 2029 A EUR Acc"
        dossier = {
            "allocation_actuelle": {
                "lignes": [
                    {
                        "support": "Support obligataire vide",
                        "isin": "FR0013505450",
                        "classe": "Obligations",
                        "encours_eur": 1000.0,
                        "statut_eligibilite": "ouvert",
                    },
                ]
            },
            "referentiel_cabinet": {
                "listes_types": [
                    {
                        "id": "liste_oblig",
                        "nom": "Liste Obligataire",
                        "fonds": [
                            {"isin": fund_isin, "nom": fund_isin, "poids_cible_pct": 100.0, "statut_eligibilite": "ouvert"},
                        ],
                    }
                ]
            },
        }
        fake_reply = (
            f"Réallouer vers {fund_isin}.\n"
            f"Maintenir {fund_name} ({fund_isin}) en portefeuille.\n"
            f"| {fund_name} | {fund_isin} | 100 % |\n\n"
            "```json_arbitrage\n"
            "{\n"
            '  "profil_cible": "Équilibré",\n'
            '  "synthese_arbitrage": "Arbitrage obligataire",\n'
            '  "desinvestissements": [{"isin": "FR0013505450", "nom": "FR0013505450", "pourcentage": 100}],\n'
            f'  "reinvestissements": [{{"isin": "{fund_isin}", "nom": "{fund_isin}", "pourcentage": 100}}]\n'
            "}\n"
            "```\n"
        )
        with patch.object(contract_ai_advisor, "get_fund_contract_status", return_value="ouvert"):
            prop = contract_ai_advisor.parse_and_validate_arbitrage_proposal(
                fake_reply,
                dossier,
                contrat_nom="CRISTALLIANCE AVENIR",
                isin_names={fund_isin: fund_name},
            )
        self.assertIsNotNone(prop)
        self.assertEqual(prop["desinvestissements"][0]["nom"], "Support obligataire vide")
        self.assertEqual(prop["reinvestissements"][0]["nom"], fund_name)
        self.assertEqual(prop["reinvestissements"][0]["isin"], fund_isin)

        enriched = contract_ai_advisor._enrich_markdown_with_fund_names(
            f"Réallouer vers {fund_isin}.\n"
            f"Maintenir {fund_name} ({fund_isin}) en portefeuille.\n"
            f"| {fund_name} | {fund_isin} | 100 % |\n",
            {fund_isin: fund_name},
        )
        lines = enriched.splitlines()
        self.assertEqual(lines[0], f"Réallouer vers {fund_name} ({fund_isin}).")
        self.assertEqual(lines[1], f"Maintenir {fund_name} ({fund_isin}) en portefeuille.")
        self.assertEqual(lines[2], f"| {fund_name} | {fund_isin} | 100 % |")

    def test_compute_sri_weighted_prefers_sri_over_empty_srri(self) -> None:
        import contract_ai_advisor
        import numpy as np
        import pandas as pd

        df = pd.DataFrame(
            {
                "SRRI": [np.nan, np.nan, np.nan],
                "SRI": [2, 4, 9],
                "Encours en €": [1000.0, 3000.0, 500.0],
            }
        )
        # Seules les lignes SRI 2 (1000 €) et 4 (3000 €) sont valides -> (2*1000 + 4*3000) / 4000 = 3.5
        self.assertEqual(contract_ai_advisor._compute_sri_weighted(df), 3.5)

    def test_antigravity_cli_health_parses_models_in_temp_dir(self) -> None:
        import contract_ai_advisor
        import os

        captured: dict = {}

        def _fake_run(cmd, **kwargs):
            captured["cmd"] = list(cmd)
            captured["cwd"] = kwargs.get("cwd")
            captured["env"] = dict(kwargs.get("env") or {})
            captured["stdin"] = kwargs.get("stdin")
            proc = MagicMock()
            proc.returncode = 0
            proc.stderr = ""
            proc.stdout = (
                "\r\x1b[2K⠋ Fetching available models..."
                "\r\x1b[2Kgemini-4-hydrogen-low\tGemini Hydrogen (Low)\n"
                "gemini-4-neon-medium     Gemini Neon (Medium)\n"
                "claude-sonnet-5-5-high\tClaude Sonnet 5.5 (High)\n"
            )
            return proc

        with patch.dict(
            os.environ,
            {
                "ANTIGRAVITY_CONVERSATION_ID": "secret-conv",
                "ANTIGRAVITY_CSRF_TOKEN": "secret-csrf",
                "ANTIGRAVITY_PROJECT_ID": "secret-proj",
            },
            clear=False,
        ), patch.object(
            contract_ai_advisor, "_resolve_agy_binary", return_value="/usr/local/bin/agy"
        ), patch.object(
            contract_ai_advisor.subprocess, "run", side_effect=_fake_run
        ):
            health = contract_ai_advisor.check_antigravity_cli_health()

        self.assertTrue(health["ok"])
        self.assertEqual(
            health["models"],
            ["gemini-4-hydrogen-low", "gemini-4-neon-medium", "claude-sonnet-5-5-high"],
        )
        self.assertEqual(health["labels"]["gemini-4-neon-medium"], "Gemini Neon (Medium)")
        self.assertEqual(health["recommended"], "gemini-4-neon-medium")
        self.assertEqual(captured["cmd"], ["/usr/local/bin/agy", "models"])
        self.assertNotEqual(Path(captured["cwd"]).resolve(), Path(APP_DIR).resolve())
        self.assertFalse(Path(captured["cwd"]).exists(), "Le répertoire temporaire doit être supprimé après l'appel")
        for key in ("ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_CSRF_TOKEN", "ANTIGRAVITY_PROJECT_ID"):
            self.assertNotIn(key, captured["env"])

    def test_request_contract_analysis_via_antigravity_cli_isolated_no_pii(self) -> None:
        import contract_ai_advisor
        import os

        gw = hybrid_privacy_gateway.HybridPrivacyGateway(demo_mode=True)
        bernard_code = gw.vault.clients["BERNARD Anne"]
        dossier_res = contract_ai_advisor.build_contract_360_dossier(
            client=bernard_code,
            demo_mode=True,
            anonymize=True,
            include_model_lists=True,
            gateway=gw,
        )
        held_line = next(
            ln
            for ln in dossier_res["dossier"]["allocation_actuelle"]["lignes"]
            if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", str(ln.get("isin") or ""))
        )
        held_isin = held_line["isin"]
        held_nom = held_line["support"]

        fake_reply_text = (
            f"### Synthèse pour {bernard_code}\n\n"
            f"Maintenir {held_isin} conforme au profil.\n\n"
            "```json_arbitrage\n"
            "{\n"
            '  "profil_cible": "Équilibré",\n'
            '  "synthese_arbitrage": "Rééquilibrage simple",\n'
            f'  "desinvestissements": [{{"isin": "{held_isin}", "nom": "{held_isin}", "pourcentage": 25}}],\n'
            f'  "reinvestissements": [{{"isin": "{held_isin}", "nom": "{held_isin}", "pourcentage": 100}}]\n'
            "}\n"
            "```\n"
        )
        captured: dict = {}

        def _fake_run(cmd, **kwargs):
            captured["cmd"] = list(cmd)
            captured["cwd"] = kwargs.get("cwd")
            captured["cwd_entries"] = list(Path(kwargs["cwd"]).iterdir()) if kwargs.get("cwd") else None
            captured["env"] = dict(kwargs.get("env") or {})
            proc = MagicMock()
            proc.returncode = 0
            proc.stderr = ""
            proc.stdout = json.dumps(
                {
                    "conversation_id": "conv-temp-1",
                    "status": "SUCCESS",
                    "response": fake_reply_text,
                    "duration_seconds": 3.21,
                    "usage": {"input_tokens": 5000, "output_tokens": 300, "thinking_tokens": 120},
                },
                ensure_ascii=False,
            )
            return proc

        with patch.dict(
            os.environ,
            {"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999", "ANTIGRAVITY_CSRF_TOKEN": "tok"},
            clear=False,
        ), patch.object(
            contract_ai_advisor, "_resolve_agy_binary", return_value="/usr/local/bin/agy"
        ), patch.object(
            contract_ai_advisor.subprocess, "run", side_effect=_fake_run
        ):
            analysis = contract_ai_advisor.request_gemini_contract_analysis(
                dossier_res,
                mode="analyse_et_arbitrage",
                profil_cible="Équilibré",
                consigne="Ne pas toucher aux lignes de anne bernard en hausse",
                model="gemini-4-hydrogen-low",
                api_key=None,
                gateway=gw,
                engine="antigravity_cli",
            )

        self.assertEqual(analysis["engine"], "antigravity_cli")
        self.assertEqual(analysis["model"], "gemini-4-hydrogen-low")
        cmd = captured["cmd"]
        self.assertIn("--sandbox", cmd)
        self.assertIn("--disable-slash-commands", cmd)
        self.assertIn("--output-format", cmd)
        self.assertIn("json", cmd)
        print_args = [a for a in cmd if a.startswith("--print=")]
        self.assertEqual(len(print_args), 1)
        prompt_sent = print_args[0]
        self.assertIn("N'utilise AUCUN outil", prompt_sent)
        self.assertNotIn("bernard", prompt_sent.lower())
        self.assertIsNone(re.search(r"\banne\b", prompt_sent, re.IGNORECASE))

        # Isolation du répertoire temporaire et des variables d'environnement
        cwd_path = Path(captured["cwd"])
        self.assertEqual(captured["cwd_entries"], [], "Le répertoire temporaire de travail doit être vide")
        self.assertNotEqual(cwd_path.resolve(), Path(APP_DIR).resolve())
        self.assertFalse(cwd_path.exists(), "Le répertoire temporaire doit être nettoyé après exécution")
        self.assertNotIn("ANTIGRAVITY_LS_ADDRESS", captured["env"])
        self.assertNotIn("ANTIGRAVITY_CSRF_TOKEN", captured["env"])

        # Réponse dé-pseudonymisée, noms de fonds enrichis et proposition validée à 100 %
        self.assertIn("BERNARD Anne", analysis["markdown"])
        self.assertNotIn(bernard_code, analysis["markdown"])
        self.assertIn(f"{held_nom} ({held_isin})", analysis["markdown"])
        self.assertIsNotNone(analysis["proposal"])
        self.assertEqual(analysis["proposal"]["reinvestissements"][0]["nom"], held_nom)
        self.assertEqual(analysis["proposal"]["reinvestissements"][0]["pourcentage"], 100.0)


if __name__ == "__main__":
    unittest.main()
