from __future__ import annotations

from backend.services.code_quality_service import CodeQualityService
from backend.services.workspace_service import WorkspaceError, WorkspaceService


def test_code_quality_scans_python_javascript_typescript_and_preserves_sources(tmp_path):
    python_source = """from __future__ import annotations
from math import sqrt as root
from .helpers import transform as helper
import os as unused_os

def normalize_values(values):
    scaled_values = [value * 2 + 1 for value in values]
    filtered_values = [value for value in scaled_values if value > 3]
    accepted_values = [value for value in filtered_values if value < 100]
    return sorted(accepted_values, reverse=True)

def normalize_items(items):
    scaled_items = [item * 2 + 1 for item in items]
    filtered_items = [item for item in scaled_items if item > 3]
    accepted_items = [item for item in filtered_items if item < 100]
    return sorted(accepted_items, reverse=True)

root(4)
helper([])
"""
    javascript_source = """import DefaultThing, {
  active as usedAlias,
  dormantValue,
} from './relative/module.js';
import * as unusedSpace from '../shared/index.js';

const output = usedAlias(4);
function convertValues(values) {
  const scaledValues = values.map((value) => value * 2 + 1);
  const filteredValues = scaledValues.filter((value) => value > 3);
  const acceptedValues = filteredValues.filter((value) => value < 100);
  return acceptedValues.sort((left, right) => right - left);
}
function convertItems(items) {
  const scaledItems = items.map((item) => item * 2 + 1);
  const filteredItems = scaledItems.filter((item) => item > 3);
  const acceptedItems = filteredItems.filter((item) => item < 100);
  return acceptedItems.sort((first, second) => second - first);
}
"""
    typescript_source = """import type {
  Model as ModelAlias,
  UnusedType,
} from '../types/index.js';
type CurrentModel = ModelAlias;
export const modelName: CurrentModel = {} as CurrentModel;
import type UnusedDefault from './default-type.js';
export function cleanModelName(input: string): string {
  const trimmedInput = input.trim().toLowerCase();
  const replacedInput = trimmedInput.replace(/[^a-z0-9]+/g, '-');
  const cleanInput = replacedInput.replace(/^-|-$/g, '');
  return cleanInput;
}
export function cleanWorkspaceName(source: string): string {
  const trimmedSource = source.trim().toLowerCase();
  const replacedSource = trimmedSource.replace(/[^a-z0-9]+/g, '-');
  const cleanSource = replacedSource.replace(/^-|-$/g, '');
  return cleanSource;
}
"""
    files = {
        "src/normalize.py": python_source,
        "src/convert.js": javascript_source,
        "src/model.ts": typescript_source,
    }
    before = {path: value.encode("utf-8") for path, value in files.items()}
    for path, content in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="") as handle:
            handle.write(content)

    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    result = CodeQualityService(workspace).scan(workspace_id)

    imports = {(item.path, item.local_name, item.module) for item in result.unused_imports}
    assert ("src/normalize.py", "unused_os", "os") in imports
    assert ("src/convert.js", "DefaultThing", "./relative/module.js") in imports
    assert ("src/convert.js", "dormantValue", "./relative/module.js") in imports
    assert ("src/convert.js", "unusedSpace", "../shared/index.js") in imports
    assert ("src/model.ts", "UnusedType", "../types/index.js") in imports
    assert ("src/model.ts", "UnusedDefault", "./default-type.js") in imports
    assert not any(item.module == "__future__" for item in result.unused_imports)
    assert not any(item.local_name in {"root", "helper", "usedAlias", "ModelAlias"} for item in result.unused_imports)
    assert any({item.name for item in finding.functions} == {"normalize_values", "normalize_items"} for finding in result.similar_functions)
    assert any({item.name for item in finding.functions} == {"convertValues", "convertItems"} for finding in result.similar_functions)
    assert any({item.name for item in finding.functions} == {"cleanModelName", "cleanWorkspaceName"} for finding in result.similar_functions)
    assert result.files_scanned == 3
    assert result.complete is True
    assert {path: (tmp_path / path).read_bytes() for path in files} == before


def test_code_quality_reports_exact_blocks_and_ignores_trivial_repetition(tmp_path):
    shared = """for record in records:
    normalized_record = normalize_record(record)
    validated_record = validate_record(normalized_record)
    stored_record = store_record(validated_record)
    audit_record(stored_record)
    publish_record(stored_record)
"""
    source = """def first(records):
""" + "".join("    " + line if line.strip() else line for line in shared.splitlines(keepends=True)) + """
def second(records):
""" + "".join("    " + line if line.strip() else line for line in shared.splitlines(keepends=True)) + """
def tiny_one():
    return True

def tiny_two():
    return True
"""
    with (tmp_path / "repeat.py").open("w", encoding="utf-8", newline="") as handle:
        handle.write(source)
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))

    result = CodeQualityService(workspace).scan(workspace_id)

    assert result.duplicate_blocks
    assert all(finding.line_count >= 6 and finding.token_count >= 30 for finding in result.duplicate_blocks)
    assert len(result.duplicate_blocks[0].occurrences) >= 2
    assert not any(item.line_count < 6 for item in result.duplicate_blocks)


def test_code_quality_unreadable_file_warning_and_partial_workspace(tmp_path, monkeypatch):
    (tmp_path / "good.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "bad.ts").write_text("export const value = 2;\n", encoding="utf-8")
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))
    original_read = workspace.read_file

    def read_file(identifier: str, relative_path: str):
        if relative_path == "bad.ts":
            raise WorkspaceError("Binary or non-UTF-8 files are not supported", code="binary_file")
        return original_read(identifier, relative_path)

    monkeypatch.setattr(workspace, "read_file", read_file)
    result = CodeQualityService(workspace).scan(workspace_id)

    assert result.complete is False
    assert result.files_scanned == 1
    assert result.skipped_files == 1
    assert any("bad.ts" in warning for warning in result.warnings)


def test_code_quality_scales_to_many_source_files(tmp_path):
    for index in range(300):
        (tmp_path / f"module_{index:04}.ts").write_text(
            f"export function value{index}(input: number): number {{ return input + {index}; }}\n",
            encoding="utf-8",
        )
    workspace = WorkspaceService()
    workspace_id, _ = workspace.open_workspace(str(tmp_path))

    result = CodeQualityService(workspace).scan(workspace_id)

    assert result.complete is True
    assert result.files_scanned == 300
    assert result.duration_ms < 20_000
