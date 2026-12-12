"""Executable, PostgreSQL-independent checks for S01-S15 contracts."""
from __future__ import annotations

import ast
import inspect as pyinspect
import re
from pathlib import Path

from sqlalchemy import Boolean, DateTime, JSON, inspect

from eduagent.analysis import AnalyticalRecord
from eduagent.storage.postgres import (
    Base, CriterionEvaluationRow, MaterialIdentityRow, MaterialProcessingRow,
    MaterialRow, MaterialSourceRow, MaterialStageRow, MaterialVersionRow,
    MethodologyPolicyRow, ModerationResultRow, PostgresRepository,
    ProcessingRunRow, SourceAliasRow, SourceIdentityRow,
)

ROOT=Path(__file__).resolve().parents[1]
MODEL_CLASSES={model.__name__:model for model in (
    MaterialRow,MaterialVersionRow,MaterialIdentityRow,SourceIdentityRow,SourceAliasRow,
    MaterialSourceRow,MaterialProcessingRow,MaterialStageRow,ModerationResultRow,
    MethodologyPolicyRow,CriterionEvaluationRow,ProcessingRunRow,
)}
REPO_RECEIVERS={"repo","incremental_repo","repository","destination","destination_repo",
    "pg_repo","check"}


def _selected_model(node: ast.AST):
    for item in ast.walk(node):
        if isinstance(item,ast.Call):
            name=(item.func.id if isinstance(item.func,ast.Name) else
                  item.func.attr if isinstance(item.func,ast.Attribute) else "")
            if name in {"select","get"}:
                for arg in item.args:
                    if isinstance(arg,ast.Name) and arg.id in MODEL_CLASSES:
                        return MODEL_CLASSES[arg.id]
    return None


class _ORMAttributeVisitor(ast.NodeVisitor):
    def __init__(self, models_by_name, collection_models):
        self.models_by_name=models_by_name
        self.collection_models=collection_models
        self.errors=[]
        self.variable_models={}

    def visit_FunctionDef(self,node):
        prior=self.collection_models
        self.collection_models=dict(prior)
        for arg in [*node.args.posonlyargs,*node.args.args,*node.args.kwonlyargs]:
            annotation=arg.annotation
            names=[item.id for item in ast.walk(annotation) if isinstance(item,ast.Name)] if annotation else []
            model=next((MODEL_CLASSES[name] for name in names if name in MODEL_CLASSES),None)
            if model:self.collection_models[arg.arg]=model
        for statement in node.body:self.visit(statement)
        self.collection_models=prior

    def visit_Assign(self,node):
        model=_selected_model(node.value)
        if model:
            for target in node.targets:
                for name in self._target_names(target):self.collection_models[name]=model
        self.generic_visit(node)

    def visit_AnnAssign(self,node):
        model=_selected_model(node.value) if node.value is not None else None
        if model:
            for name in self._target_names(node.target):self.collection_models[name]=model
        self.generic_visit(node)

    @staticmethod
    def _target_names(target):
        if isinstance(target,ast.Name):return [target.id]
        if isinstance(target,(ast.Tuple,ast.List)):
            return [name for child in target.elts for name in _ORMAttributeVisitor._target_names(child)]
        return []

    def visit_For(self,node):
        model=self.collection_models.get(node.iter.id) if isinstance(node.iter,ast.Name) else None
        model=model or _selected_model(node.iter)
        before=self.variable_models.copy()
        if model:
            for name in self._target_names(node.target):self.variable_models[name]=model
        for statement in node.body:self.visit(statement)
        self.variable_models=before
        for statement in node.orelse:self.visit(statement)

    def _visit_comprehension(self,node):
        before=self.variable_models.copy()
        for generator in node.generators:
            model=self.collection_models.get(generator.iter.id) if isinstance(generator.iter,ast.Name) else None
            model=model or _selected_model(generator.iter)
            if model:
                for name in self._target_names(generator.target):self.variable_models[name]=model
            for condition in generator.ifs:self.visit(condition)
        for child in ast.iter_child_nodes(node):self.visit(child)
        self.variable_models=before

    def visit_ListComp(self,node):self._visit_comprehension(node)
    def visit_SetComp(self,node):self._visit_comprehension(node)
    def visit_GeneratorExp(self,node):self._visit_comprehension(node)
    def visit_DictComp(self,node):self._visit_comprehension(node)

    def visit_Attribute(self,node):
        if isinstance(node.value,ast.Name):
            model=self.variable_models.get(node.value.id) or self.models_by_name.get(node.value.id)
            if model and node.attr not in inspect(model).attrs:
                self.errors.append(f"{node.lineno}: {model.__name__}.{node.attr} is not mapped")
        self.generic_visit(node)


def test_acceptance_scenario_orm_attributes_exist_on_actual_mappers():
    visitor=_ORMAttributeVisitor(MODEL_CLASSES,{})
    for relative in ("tests/integration/test_postgres_incremental.py",
                     "tests/integration/test_postgres_host.py"):
        visitor.visit(ast.parse((ROOT/relative).read_text(encoding="utf-8"),filename=relative))
    assert not visitor.errors,"\n".join(visitor.errors)


def test_acceptance_models_match_the_fields_and_relations_the_scenarios_use():
    expected_tables={
        MaterialRow:"materials",MaterialVersionRow:"material_versions",
        MaterialIdentityRow:"material_identities",SourceIdentityRow:"source_identities",
        SourceAliasRow:"source_aliases",MaterialSourceRow:"material_sources",
        MaterialProcessingRow:"material_processing",MaterialStageRow:"material_stage_runs",
        ModerationResultRow:"moderation_results",MethodologyPolicyRow:"methodology_policies",
        CriterionEvaluationRow:"criterion_evaluations",ProcessingRunRow:"processing_runs",
    }
    expected_primary_keys={
        MaterialRow:{"id"},MaterialVersionRow:{"version_id"},
        MaterialIdentityRow:{"material_id"},SourceIdentityRow:{"source_identity_id"},
        SourceAliasRow:{"source_id"},MaterialSourceRow:{"material_id","source_id"},
        MaterialProcessingRow:{"material_id"},MaterialStageRow:{"stage_run_id"},
        ModerationResultRow:{"result_id"},MethodologyPolicyRow:{"policy_digest"},
        CriterionEvaluationRow:{"result_id","criterion_id"},ProcessingRunRow:{"run_id"},
    }
    for model,table in expected_tables.items():
        mapper=inspect(model)
        assert mapper.local_table.name==table
        assert set(mapper.column_attrs.keys())==set(mapper.local_table.c.keys())
        assert {column.name for column in mapper.local_table.primary_key.columns}==expected_primary_keys[model]
        # The repository intentionally models links with explicit FKs rather
        # than ORM relationships; scenario code must query those mapped rows.
        assert not mapper.relationships
        for column in mapper.local_table.c:
            if column.name.endswith("_at"):
                assert isinstance(column.type,DateTime) and column.type.timezone

    assert set(inspect(MaterialRow).column_attrs.keys())==set(AnalyticalRecord.model_fields)
    assert "current" in inspect(ModerationResultRow).attrs
    assert "is_current" not in inspect(ModerationResultRow).attrs
    assert "is_current" in inspect(MaterialVersionRow).attrs
    for model,flag in ((SourceIdentityRow,"active"),(MaterialIdentityRow,"active"),
                       (MaterialSourceRow,"active"),(MaterialProcessingRow,"active"),
                       (ModerationResultRow,"current"),(MaterialVersionRow,"is_current")):
        column=inspect(model).local_table.c[flag]
        assert isinstance(column.type,Boolean) and not column.nullable

    fk_targets={
        SourceAliasRow:{("source_identity_id","source_identities","source_identity_id")},
        MaterialSourceRow:{("material_id","materials","id")},
        MaterialVersionRow:{("material_id","materials","id")},
        MaterialProcessingRow:{("material_id","materials","id"),
            ("last_seen_run_id","processing_runs","run_id")},
        MaterialStageRow:{("run_id","processing_runs","run_id")},
        ModerationResultRow:{("material_id","materials","id")},
        CriterionEvaluationRow:{("result_id","moderation_results","result_id")},
    }
    for model,expected in fk_targets.items():
        actual={(fk.parent.name,fk.column.table.name,fk.column.name)
            for fk in inspect(model).local_table.foreign_keys}
        assert expected<=actual,(model.__name__,expected-actual)
    assert isinstance(inspect(ProcessingRunRow).local_table.c.summary.type,JSON)
    assert isinstance(inspect(MaterialVersionRow).local_table.c.source_fingerprints.type,JSON)
    assert isinstance(inspect(CriterionEvaluationRow).local_table.c.evidence.type,JSON)
    nullable_columns={
        MaterialRow:{"moderation_score"},
        ProcessingRunRow:{"deadline_at","finished_at"},
        MaterialProcessingRow:{"current_policy_digest","last_seen_run_id"},
        MaterialStageRow:{"output_digest"},
        ModerationResultRow:{"score"},
        CriterionEvaluationRow:{"criterion_kind","mandatory"},
    }
    for model,expected in nullable_columns.items():
        assert {column.name for column in inspect(model).local_table.c if column.nullable}==expected
    constraints={
        MaterialRow:inspect(MaterialRow).local_table.constraints,
        ProcessingRunRow:inspect(ProcessingRunRow).local_table.constraints,
        MaterialStageRow:inspect(MaterialStageRow).local_table.constraints,
        ModerationResultRow:inspect(ModerationResultRow).local_table.constraints,
    }
    rendered={model:{constraint.name:str(constraint.sqltext)
        for constraint in values if getattr(constraint,"name",None) and hasattr(constraint,"sqltext")}
        for model,values in constraints.items()}
    assert "needs_review" in rendered[MaterialRow]["ck_material_moderation_status"]
    assert "cancelled" in rendered[ProcessingRunRow]["ck_processing_run_status"]
    assert "stale" in rendered[MaterialStageRow]["ck_stage_status"]
    assert "needs_review" in rendered[ModerationResultRow]["ck_moderation_decision"]


def test_repository_calls_in_acceptance_scenarios_match_real_signatures():
    errors=[]
    for relative in ("tests/integration/test_postgres_incremental.py",
                     "tests/integration/test_postgres_host.py",
                     "scripts/run_incremental_acceptance.py"):
        tree=ast.parse((ROOT/relative).read_text(encoding="utf-8"),filename=relative)
        for node in ast.walk(tree):
            if not isinstance(node,ast.Call) or not isinstance(node.func,ast.Attribute):continue
            receiver=node.func.value
            if isinstance(receiver,ast.Name) and receiver.id in REPO_RECEIVERS:
                method=node.func.attr
                if not hasattr(PostgresRepository,method):
                    errors.append(f"{relative}:{node.lineno}: PostgresRepository has no {method}()")
                    continue
                signature=pyinspect.signature(getattr(PostgresRepository,method))
                try:
                    placeholders=[None]*len(node.args)
                    keywords={kw.arg:None for kw in node.keywords if kw.arg is not None}
                    signature.bind(object(),*placeholders,**keywords)
                except TypeError as exc:
                    errors.append(f"{relative}:{node.lineno}: {method}{signature}: {exc}")
    assert not errors,"\n".join(errors)


def test_runner_raw_sql_assertions_reference_real_tables_and_columns():
    source=(ROOT/"scripts/run_incremental_acceptance.py").read_text(encoding="utf-8")
    tree=ast.parse(source)
    function=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=="_sql_assertions")
    statements_node=next(node.value for node in ast.walk(function)
        if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="statements" for t in node.targets))
    models={mapper.class_.__tablename__:mapper.class_ for mapper in Base.registry.mappers}
    errors=[];placeholder_schema="eduagent_contract"
    for key,value in zip(statements_node.keys,statements_node.values):
        if not isinstance(value,ast.JoinedStr):continue
        sql="".join(part.value if isinstance(part,ast.Constant) else placeholder_schema
            for part in value.values)
        aliases={}
        pattern=rf'\b(?:FROM|JOIN)\s+"{placeholder_schema}"\.([a-z_]+)(?:\s+([a-z_]+))?'
        for match in re.finditer(pattern,sql,re.IGNORECASE):
            table,alias=match.groups();model=models.get(table)
            if model is None:
                errors.append(f"{key.value}: table {table!r} is not mapped")
                continue
            alias=(alias or table).lower()
            if alias not in {"where","group","order","having","left","right","inner","outer","on"}:
                aliases[alias]=model
        for alias,column in re.findall(r'\b([a-z_]+)\.([a-z_]+)\b',sql,re.IGNORECASE):
            model=aliases.get(alias.lower())
            if model and column not in inspect(model).local_table.c:
                errors.append(f"{key.value}: {model.__tablename__}.{column} is not a column")
    assert not errors,"\n".join(errors)

