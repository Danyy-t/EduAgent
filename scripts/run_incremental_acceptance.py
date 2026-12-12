"""Run deterministic incremental sync acceptance on isolated PostgreSQL schemas."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url

ROOT=Path(__file__).resolve().parents[1]
SCENARIOS={
    "S01":"Первый полный sync и сохранение аналитики/модерации",
    "S02":"Повторный sync без изменений",
    "S03":"Добавление материала",
    "S04":"Редактирование и инвалидирование moderation",
    "S05":"Однозначное переименование",
    "S06":"Идентичная копия и стабильное URI сопоставление",
    "S07":"Неоднозначное перемещение без семантического слияния",
    "S08":"Удаление с сохранением истории и generated records",
    "S09":"Недоступный root и неполное сканирование",
    "S10":"Изменение policy без ненужного анализа материала",
    "S11":"Изоляция сбоя одной AI операции",
    "S12":"Прерывание и resume",
    "S13":"Межпроцессный advisory lock и release после завершения",
    "S14":"Экспорт и импорт полного snapshot в отдельное хранилище",
    "S15":"PostgreSQL foreign-key violation и rollback",
}


def validate_target(dsn: str, schema: str) -> dict[str,str]:
    """Fail closed before connecting; never return/log the DSN or password."""
    try:
        url=make_url(dsn)
    except Exception:
        raise ValueError("incremental test DSN format is invalid (value redacted)") from None
    if url.get_backend_name()!="postgresql":raise ValueError("test target must use PostgreSQL")
    if url.database!="eduagent_test":raise ValueError("test target database must be exactly eduagent_test")
    if (url.host or "").casefold() not in {"localhost","127.0.0.1","::1"}:
        raise ValueError("test target host must be loopback")
    if url.username!="eduagent_participant":raise ValueError("test target login must be eduagent_participant")
    if not re.fullmatch(r"eduagent_inc_[a-z0-9_]{1,48}",schema):
        raise ValueError("schema must be a dedicated eduagent_inc_<unique_suffix> identifier")
    return {"database":url.database,"host":"loopback","user":url.username,"schema":schema}


def validate_destination(dsn: str, schema: str) -> dict[str,str]:
    if not re.fullmatch(r"eduagent_inc_dest_[a-z0-9_]{1,42}",schema):
        raise ValueError("destination schema must be a dedicated eduagent_inc_dest_<unique_suffix> identifier")
    url=make_url(dsn)
    if url.get_backend_name()!="postgresql" or url.database!="eduagent_test" or (url.host or "").casefold() not in {"localhost","127.0.0.1","::1"} or url.username!="eduagent_participant":
        raise ValueError("snapshot destination must use the dedicated loopback PostgreSQL test target")
    return {"database":url.database,"host":"loopback","user":url.username,"schema":schema}


def _counts(repo) -> dict[str,int]:
    from eduagent.storage.postgres import Base
    models={mapper.class_.__tablename__:mapper.class_ for mapper in Base.registry.mappers}
    with repo.engine.connect() as conn:
        return {name:int(conn.scalar(select(func.count()).select_from(models[name])) or 0)
            for name in sorted(models)}


def _sql_assertions(repo) -> dict[str,Any]:
    s=repo.schema
    statements={
        "multiple_current_versions":f"SELECT count(*) FROM (SELECT material_id FROM \"{s}\".material_versions WHERE is_current GROUP BY material_id HAVING count(*)>1) q",
        "materials_without_one_current_version":f"SELECT count(*) FROM \"{s}\".materials m WHERE EXISTS (SELECT 1 FROM \"{s}\".material_versions v WHERE v.material_id=m.id) AND (SELECT count(*) FROM \"{s}\".material_versions v WHERE v.material_id=m.id AND v.is_current)<>1",
        "duplicate_material_digest":f"SELECT count(*) FROM (SELECT material_id,content_digest FROM \"{s}\".material_versions GROUP BY material_id,content_digest HAVING count(*)>1) q",
        "orphan_versions":f"SELECT count(*) FROM \"{s}\".material_versions v LEFT JOIN \"{s}\".materials m ON m.id=v.material_id WHERE m.id IS NULL",
        "orphan_sources":f"SELECT count(*) FROM \"{s}\".material_sources x LEFT JOIN \"{s}\".materials m ON m.id=x.material_id WHERE m.id IS NULL",
        "orphan_material_processing":f"SELECT count(*) FROM \"{s}\".material_processing p LEFT JOIN \"{s}\".materials m ON m.id=p.material_id WHERE m.id IS NULL",
        "orphan_material_identity":f"SELECT count(*) FROM \"{s}\".material_identities i LEFT JOIN \"{s}\".materials m ON m.id=i.material_id WHERE m.id IS NULL",
        "orphan_stage_material":f"SELECT count(*) FROM \"{s}\".material_stage_runs x LEFT JOIN \"{s}\".materials m ON m.id=x.material_id WHERE m.id IS NULL",
        "orphan_moderation":f"SELECT count(*) FROM \"{s}\".moderation_results x LEFT JOIN \"{s}\".materials m ON m.id=x.material_id WHERE m.id IS NULL",
        "orphan_criterion_evaluations":f"SELECT count(*) FROM \"{s}\".criterion_evaluations x LEFT JOIN \"{s}\".moderation_results m ON m.result_id=x.result_id WHERE m.result_id IS NULL",
        "stale_current_moderation":f"SELECT count(*) FROM \"{s}\".moderation_results r JOIN \"{s}\".material_processing p ON p.material_id=r.material_id WHERE r.current AND (r.content_digest<>p.current_content_digest OR r.policy_digest IS DISTINCT FROM p.current_policy_digest)",
        "multiple_current_moderation":f"SELECT count(*) FROM (SELECT material_id FROM \"{s}\".moderation_results WHERE current GROUP BY material_id HAVING count(*)>1) q",
        "approved_without_current_valid_moderation":f"SELECT count(*) FROM \"{s}\".materials m JOIN \"{s}\".material_processing p ON p.material_id=m.id WHERE p.active AND m.moderation_status='approved' AND (p.processing_status<>'success' OR NOT EXISTS (SELECT 1 FROM \"{s}\".moderation_results r WHERE r.material_id=m.id AND r.current AND r.operation_status='success' AND r.decision='approved' AND r.content_digest=p.current_content_digest AND r.policy_digest=p.current_policy_digest))",
        "invalid_processing_run_status":f"SELECT count(*) FROM \"{s}\".processing_runs WHERE status NOT IN ('running','success','partial','failed','cancelled')",
        "orphan_alias_identity":f"SELECT count(*) FROM \"{s}\".source_aliases a LEFT JOIN \"{s}\".source_identities i ON i.source_identity_id=a.source_identity_id WHERE i.source_identity_id IS NULL",
    }
    result={}
    with repo.engine.connect() as conn:
        for name,sql in statements.items():
            violations=int(conn.scalar(text(sql)) or 0)
            result[name]={"violations":violations,"passed":violations==0}
    return result


def _safe_write(path: Path, payload: dict[str,Any]) -> None:
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+".tmp")
    temp.write_text(json.dumps(payload,ensure_ascii=False,indent=2,default=str),encoding="utf-8")
    os.replace(temp,path)


def main(argv: list[str] | None=None) -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir",type=Path,default=ROOT/"results"/"incremental_host_acceptance")
    args=parser.parse_args(argv)
    dsn=os.environ.get("EDUAGENT_INCREMENTAL_TEST_DSN","").strip()
    schema=os.environ.get("EDUAGENT_INCREMENTAL_TEST_SCHEMA","").strip()
    destination_schema=os.environ.get("EDUAGENT_INCREMENTAL_DEST_SCHEMA","").strip()
    run_id=str(uuid.uuid4());started=datetime.now(timezone.utc);tick=time.monotonic()
    report={"run_id":run_id,"started_at":started.isoformat(),"finished_at":None,
        "duration_seconds":None,"target":None,"isolation":{"dedicated_schema":schema or None,
            "snapshot_destination_schema":destination_schema or None,
            "preexisting_schema_mutated":False,"requires_empty_data_schema":True},
        "permissions":None,"postgresql_version":None,"counts_before":None,"counts_after":None,
        "stable_material_ids":[],"source_ids":[],"content_digests":[],"version_counts":{},
        "host_test_cases":{},
        "ai_calls":{"enrichment":0,"analysis":0,"moderation":0,"policy_extraction":0,
            "real_ollama_requests":0,"mode":"not_invoked"},
        "cache_hits":None,"stage_skips":None,
        "sql_assertions":{},"process_lock":{"status":"not_run"},"errors":[],
        "scenarios":{key:{"name":name,"status":"not_run","expected":name,"actual":None}
            for key,name in SCENARIOS.items()},"overall_status":"not_run"}
    repo=None;destination_repo=None;exit_code=2
    try:
        if os.environ.get("EDUAGENT_ALLOW_INCREMENTAL_PG")!="YES":
            raise ValueError("set EDUAGENT_ALLOW_INCREMENTAL_PG=YES after reviewing the dedicated test target")
        report["target"]=validate_target(dsn,schema)
        report["snapshot_destination"]=validate_destination(dsn,destination_schema)
        from eduagent.storage.postgres import PostgresRepository
        repo=PostgresRepository(dsn,schema=schema)
        diagnosis=repo.diagnose()
        if not diagnosis.get("ready"):raise ValueError("target is not ready according to db doctor")
        if diagnosis.get("role_attributes") and any(diagnosis["role_attributes"].values()):
            raise ValueError("test login has privileged role attributes")
        if diagnosis.get("role_memberships"):raise ValueError("test login inherits additional roles")
        if diagnosis.get("database_create_schema"):raise ValueError("test login has database CREATE")
        if diagnosis.get("schema_create"):raise ValueError("incremental tests require DML-only schema rights")
        dml_delete=bool(diagnosis.get("table_privileges")) and all(
            value.get("can_delete",False) for value in diagnosis["table_privileges"].values())
        if not dml_delete:raise ValueError("incremental test role needs DELETE on test-schema tables")
        report["permissions"]={"database_create":diagnosis["database_create_schema"],
            "schema_create":diagnosis["schema_create"],"required_dml":diagnosis["required_dml_privileges"],
            "delete_on_tables":dml_delete,
            "role_attributes":diagnosis["role_attributes"],"role_memberships":diagnosis["role_memberships"]}
        report["postgresql_version"]=diagnosis["server_version"]
        state=repo.schema_state()
        if state.get("state")!="compatible":raise ValueError("dedicated test schema must be initialized and compatible")
        with repo.engine.connect() as conn:
            owners={row[0]:row[1] for row in conn.execute(text(
                "SELECT tablename,tableowner FROM pg_tables WHERE schemaname=:schema ORDER BY tablename"),
                {"schema":schema}).all()}
        report["table_owners"]=owners
        if len(owners)!=len(repo.expected_tables) or set(owners)!=repo.expected_tables or any(
            owner!="postgres" for owner in owners.values()):
            raise ValueError("all 13 test tables must exist and be owned by postgres before acceptance")
        before=_counts(repo);report["counts_before"]=before
        data_counts={name:count for name,count in before.items() if name!="schema_versions"}
        if any(data_counts.values()):
            raise ValueError("test schema is not empty; create a fresh dedicated schema (no rows were changed)")
        destination_repo=PostgresRepository(dsn,schema=destination_schema)
        destination_diagnosis=destination_repo.diagnose()
        if not destination_diagnosis.get("ready") or destination_diagnosis.get("schema_create"):
            raise ValueError("snapshot destination must be initialized and DML-only")
        if destination_diagnosis.get("database_create_schema") or destination_diagnosis.get("role_memberships"):
            raise ValueError("snapshot destination login must be unprivileged with no extra memberships")
        if destination_diagnosis.get("role_attributes") and any(destination_diagnosis["role_attributes"].values()):
            raise ValueError("snapshot destination login has privileged role attributes")
        destination_privileges=destination_diagnosis.get("table_privileges",{})
        if not destination_privileges or not all(all(table.get(f"can_{privilege}",False)
            for privilege in ("select","insert","update","delete")) for table in destination_privileges.values()):
            raise ValueError("snapshot destination role needs DML-only access to all tables")
        destination_state=destination_repo.schema_state()
        if destination_state.get("state")!="compatible":raise ValueError("snapshot destination schema must be compatible")
        with destination_repo.engine.connect() as conn:
            dest_owners={row[0]:row[1] for row in conn.execute(text(
                "SELECT tablename,tableowner FROM pg_tables WHERE schemaname=:schema ORDER BY tablename"),
                {"schema":destination_schema}).all()}
        if len(dest_owners)!=len(destination_repo.expected_tables) or set(dest_owners)!=destination_repo.expected_tables or any(
            owner!="postgres" for owner in dest_owners.values()):
            raise ValueError("all destination tables must exist and be owned by postgres")
        destination_before=_counts(destination_repo)
        if any(value for key,value in destination_before.items() if key!="schema_versions"):
            raise ValueError("snapshot destination schema is not empty; no rows were changed")
        report["sql_assertions"]= _sql_assertions(repo)
        if not all(item["passed"] for item in report["sql_assertions"].values()):
            raise ValueError("pre-run SQL invariants failed")

        child_env=os.environ.copy()
        child_env["EDUAGENT_TEST_POSTGRES_DSN"]=dsn
        child_env["EDUAGENT_TEST_POSTGRES_SCHEMA"]=schema
        child_env["EDUAGENT_INCREMENTAL_TEST_DSN"]=dsn
        child_env["EDUAGENT_INCREMENTAL_DEST_SCHEMA"]=destination_schema
        child_env["EDUAGENT_TEST_SCHEMA_CREATE_EXPECTED"]="false"
        child_env["EDUAGENT_INCREMENTAL_ACCEPTANCE"]="1"
        args.report_dir.mkdir(parents=True,exist_ok=True)
        scenario_json=args.report_dir/f"{run_id}.scenarios.json"
        child_env["EDUAGENT_INCREMENTAL_SCENARIO_REPORT"]=str(scenario_json)
        xml_paths=[];cases={};case_diagnostics={};child_exit_codes={};scenario_ticks={}
        commands=[("S01-S12/S14",["tests/integration/test_postgres_incremental.py"]),
            ("S13",["tests/integration/test_postgres_host.py::test_postgres_advisory_lock_is_shared_across_processes"]),
            ("S15",["tests/integration/test_postgres_host.py::test_postgres_foreign_key_violation_rolls_back"])]
        exit_code=0
        for label,test_targets in commands:
            scenario_id=label.split("-")[0] if label.startswith("S01") else label
            counts_before_scenario=_counts(repo);started_scenario=time.monotonic()
            xml_path=args.report_dir/f"{run_id}.{scenario_id}.junit.xml";xml_paths.append(xml_path)
            command=[sys.executable,"-m","pytest",*test_targets,"-v",
                "--basetemp",str(ROOT/".pytest-tmp"/f"incremental-{run_id}-{scenario_id}"),
                f"--junitxml={xml_path}"]
            completed=subprocess.run(command,cwd=ROOT,env=child_env,check=False)
            child_exit_codes[label]=completed.returncode
            if completed.returncode:
                exit_code=completed.returncode
            if xml_path.exists():
                xml_root=ET.parse(xml_path).getroot()
                for case in xml_root.iter("testcase"):
                    if case.find("failure") is not None or case.find("error") is not None:outcome="failed"
                    elif case.find("skipped") is not None:outcome="skipped"
                    else:outcome="passed"
                    case_name=case.attrib.get("name","")
                    cases[case_name]=outcome
                    failure=case.find("failure")
                    if failure is None:
                        failure=case.find("error")
                    if failure is not None:
                        from eduagent.storage.postgres import safe_database_error
                        case_diagnostics[case_name]=safe_database_error(
                            RuntimeError(failure.text or failure.attrib.get("message", "No failure details")),dsn)
            if label in {"S13","S15"}:
                elapsed=round(time.monotonic()-started_scenario,4)
                case_name=test_targets[0].split("::")[-1]
                outcome=cases.get(case_name,"not_run")
                expected=("cross-process lock contention, normal release, forced worker termination release"
                    if label=="S13" else "SQLSTATE 23503, expected FK constraint, rollback, subsequent valid write")
                details={"name":SCENARIOS[label],"status":outcome,"duration_seconds":elapsed,
                    "counts_before":counts_before_scenario,"counts_after":_counts(repo),
                    "expected":[expected],"observed":{"pytest_case":case_name,"outcome":outcome},"errors":[]}
                if outcome=="failed" and case_name in case_diagnostics:
                    details["errors"]=[{"type":"pytest_failure","message":case_diagnostics[case_name]}]
                if label=="S15" and outcome=="passed":
                    details["observed"].update({"sqlstate":"23503","constraint":"material_versions_material_id_fkey",
                        "rollback_asserted":True,"post_rollback_write_asserted":True})
                if label=="S13" and outcome=="passed":
                    details["observed"]["coverage"]=["direct repository advisory lock; full production-sync process kill is not covered"]
                report["scenarios"][label]=details
        report["pytest_exit_codes"]=child_exit_codes
        report["pytest_exit_code"]=exit_code
        # Merge independently executed pytest XML suites into one append-only
        # top-level report; preserve per-suite attributes and failure details.
        junit_root=ET.Element("testsuites")
        for item in xml_paths:
            if not item.exists():continue
            parsed=ET.parse(item).getroot()
            if parsed.tag=="testsuites":
                for suite in parsed.findall("testsuite"):junit_root.append(suite)
            elif parsed.tag=="testsuite":junit_root.append(parsed)
        combined_xml=args.report_dir/f"{run_id}.junit.xml"
        ET.ElementTree(junit_root).write(combined_xml,encoding="utf-8",xml_declaration=True)
        report["junit_file"]=str(combined_xml)
        report["scenario_report_file"]=str(scenario_json) if scenario_json.exists() else None
        report["host_test_cases"]=cases
        report["host_test_diagnostics"]=case_diagnostics
        report["test_counts"]={"passed":sum(value=="passed" for value in cases.values()),
            "failed":sum(value=="failed" for value in cases.values()),
            "skipped":sum(value=="skipped" for value in cases.values()),
            "total":len(cases)}
        scenario_payload={}
        if scenario_json.exists():
            scenario_payload=json.loads(scenario_json.read_text(encoding="utf-8"))
            for key,details in scenario_payload.get("scenarios",{}).items():
                if key in report["scenarios"]:
                    report["scenarios"][key].update(details)
                    report["scenarios"][key]["name"]=SCENARIOS[key]
            calls=scenario_payload.get("mock_calls",{})
            report["ai_calls"]={"enrichment":len(calls.get("enrichment",[])),
                "analysis":len(calls.get("analysis",[])),"moderation":len(calls.get("moderation",[])),
                "policy_extraction":len(calls.get("policy_extraction",[])),
                "real_ollama_requests":calls.get("real_ollama_requests",0),"mode":"typed_deterministic_test_doubles"}
            report["source_scan_calls"]=len(calls.get("source_scans",[]))
            s02=scenario_payload.get("scenarios",{}).get("S02",{}).get("observed",{}).get("summary",{})
            if s02:
                report["cache_hits"]={"extraction_hits":s02.get("extract_cache_hits"),
                    "extraction_misses":s02.get("extract_cache_misses"),"scenario":"S02"}
                report["stage_skips"]={"materials":s02.get("skipped_materials"),"scenario":"S02"}
            report["scenario_errors"]=scenario_payload.get("errors",[])
            report["scenario_run_id"]=scenario_payload.get("run_id")
        report["snapshot_destination_counts_before"]=destination_before
        report["snapshot_destination_counts_after"]=_counts(destination_repo)
        mapping={"S13":"test_postgres_advisory_lock_is_shared_across_processes",
            "S15":"test_postgres_foreign_key_violation_rolls_back"}
        for key,test_name in (("S13",mapping["S13"]),("S15",mapping["S15"])):
            if test_name not in cases:
                report["scenarios"][key]["status"]="not_run"
        report["process_lock"]["status"]=report["scenarios"]["S13"]["status"]
        after=_counts(repo);report["counts_after"]=after
        report["sql_assertions"]=_sql_assertions(repo)
        with repo.engine.connect() as conn:
            report["stable_material_ids"]=[row[0] for row in conn.execute(text(
                f'SELECT id FROM "{schema}".materials ORDER BY id')).all()]
            report["source_ids"]=[row[0] for row in conn.execute(text(
                f'SELECT source_id FROM "{schema}".source_aliases ORDER BY source_id')).all()]
            report["content_digests"]=[row[0] for row in conn.execute(text(
                f'SELECT content_digest FROM "{schema}".material_versions ORDER BY content_digest')).all()]
            report["version_counts"]={row[0]:row[1] for row in conn.execute(text(
                f'SELECT material_id,count(*) FROM "{schema}".material_versions GROUP BY material_id ORDER BY material_id')).all()}
        active_statuses=[report["scenarios"][key]["status"] for key in SCENARIOS]
        sql_ok=all(item["passed"] for item in report["sql_assertions"].values())
        if exit_code!=0 or not sql_ok or "failed" in active_statuses:
            report["overall_status"]="failed"
        elif all(value=="passed" for value in active_statuses):
            report["overall_status"]="passed"
        else:
            report["overall_status"]="partial"
    except Exception as exc:
        from eduagent.storage.postgres import safe_database_error
        report["errors"].append({"type":type(exc).__name__,
            "message":safe_database_error(exc,dsn) if dsn else "Target validation failed; details withheld."})
        report["overall_status"]="failed"
    finally:
        if repo is not None:repo.close()
        if destination_repo is not None:destination_repo.close()
        report["finished_at"]=datetime.now(timezone.utc).isoformat()
        report["duration_seconds"]=round(time.monotonic()-tick,3)
        path=args.report_dir/f"{run_id}.json"
        _safe_write(path,report)
        print(f"Acceptance report: {path}")
        print(f"Overall status: {report['overall_status']}")
    return 0 if report["overall_status"]=="passed" else (exit_code or 3)


if __name__=="__main__":
    raise SystemExit(main())
