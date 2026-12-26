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
        self.assertEqual(len(by_id[2]["result"]["tools"]), 18)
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


if __name__ == "__main__":
    unittest.main()
