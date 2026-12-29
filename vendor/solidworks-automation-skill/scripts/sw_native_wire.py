"""带显式目标与证据的原生圆截面路径、STEP 导入和组件替换。"""
from __future__ import annotations
import json, math, os, subprocess
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

# @brief 允许最大合法规格通过标准输入传输，同时限制本机子进程的请求体积。
MAX_NATIVE_REQUEST_BYTES = 1024 * 1024

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False, str_max_length=4096)

class Sweep(Strict):
    name: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z][A-Za-z0-9_]*$')
    control_points_mm: list[tuple[float,float,float]] = Field(min_length=2,max_length=6)
    diameter_mm: float = Field(gt=0,le=100)
    color: tuple[float,float,float] = (.8,.8,.8)
    @model_validator(mode='after')
    def check(self):
        if any(not 0<=v<=1 for v in self.color): raise ValueError('RGB must be within 0..1')
        if any(abs(v)>10000 for p in self.control_points_mm for v in p): raise ValueError('Coordinate exceeds 10 m')
        if math.dist(self.control_points_mm[0],self.control_points_mm[-1])<.001: raise ValueError('Open path required')
        return self

class Box(Strict):
    name: str = Field(min_length=1,max_length=100,pattern=r'^[A-Za-z][A-Za-z0-9_]*$')
    bounds_mm: tuple[float,float,float,float,float,float]
    color: tuple[float,float,float] = (.75,.75,.75)
    @model_validator(mode='after')
    def check(self):
        if any(self.bounds_mm[i+3]<=self.bounds_mm[i] for i in range(3)): raise ValueError('Positive box dimensions required')
        if any(abs(v)>10000 for v in self.bounds_mm): raise ValueError('Coordinate exceeds 10 m')
        if any(not 0<=v<=1 for v in self.color): raise ValueError('RGB must be within 0..1')
        return self

class BuildSpec(Strict):
    sweeps: list[Sweep] = Field(default_factory=list,max_length=64)
    boxes: list[Box] = Field(default_factory=list,max_length=64)
    @model_validator(mode='after')
    def check(self):
        names=[x.name for x in self.sweeps+self.boxes]
        if not names or len(set(names))!=len(names): raise ValueError('Unique feature names required')
        return self

class Target(Strict):
    expected_document_path: str = Field(min_length=1)
    response_format: Literal['json','markdown'] = 'json'

class BuildInput(Target):
    spec_path: str = Field(min_length=1)
    dry_run: bool = True

class ImportInput(Target):
    step_path: str = Field(min_length=1)
    output_path: str = Field(min_length=1)

class ReplaceInput(Target):
    component_name: str = Field(min_length=1)
    replacement_path: str = Field(min_length=1)
    configuration: str = ''

class DeleteInput(Target):
    body_names: list[str] = Field(min_length=1,max_length=256)
    feature_name: str = Field(default='ReviewedBodyExclusion',pattern=r'^[A-Za-z][A-Za-z0-9_]*$')


def _import_step_via_com(sw, step_path: str, output_path: str) -> dict:
    """纯 COM 路径导入 STEP（复用 sw_connect.open_document 的 GetImportFileData + LoadFile4 + DumbDispatch）并保存。"""
    from scripts.sw_connect import (
        close_document,
        get_com_member as get,
        open_document,
        register_owned_document,
        save_document,
        validate_path_against_allowed_roots,
    )

    if not validate_path_against_allowed_roots(step_path):
        raise PermissionError(f"Access denied: step_path '{step_path}' is outside allowed roots (DSH_ALLOWED_ROOTS)")
    if not validate_path_against_allowed_roots(output_path):
        raise PermissionError(f"Access denied: output_path '{output_path}' is outside allowed roots (DSH_ALLOWED_ROOTS)")

    model = open_document(sw, step_path, read_only=False, silent=False, raise_on_error=True, activate=True)
    if model is None:
        raise RuntimeError(f"STEP 纯 COM 导入返回空文档对象: {step_path}")

    register_owned_document(model)
    try:
        saved = bool(save_document(model, output_path))
    except Exception:
        try:
            close_document(sw, model, force_discard=True)
        except Exception:
            pass
        raise
    if not saved:
        try:
            close_document(sw, model, force_discard=True)
        except Exception:
            pass
        raise RuntimeError(f"导入 STEP 后保存 SLDPRT 失败: {output_path}")

    bodies = get(model, 'GetBodies2', 0, False, default=None)
    body_count = len(bodies) if isinstance(bodies, (list, tuple)) else None
    title_raw = get(model, 'GetTitle', default='')
    doc_title = title_raw.strip() if isinstance(title_raw, str) else ''
    return {
        'status': 'ok',
        'mode': 'pure_com_loadfile4',
        'step_path': str(step_path),
        'output_path': str(output_path),
        'saved': True,
        'document_title': doc_title,
        'solid_body_count': body_count,
    }


def invoke_native(sw, target, action, **values):
    """仅由 MCP 在持锁期间调用；不提供任意代码或方法执行。"""
    from scripts.sw_connect import get_com_member as get
    from scripts.cad_installation import discover_installation
    from scripts.sw_connect import is_document_owned, validate_path_against_allowed_roots

    expected = Path(target)
    if not expected.is_absolute(): raise ValueError('Absolute document path required')

    if action != 'import':
        model = get(sw, 'ActiveDoc')
        if model is None or os.path.normcase(os.path.abspath(get(model, 'GetPathName'))) != os.path.normcase(os.path.abspath(str(expected))):
            raise ValueError('Active document target mismatch')
        if not validate_path_against_allowed_roots(str(expected)):
            raise PermissionError(f"Access denied: document path '{expected}' is outside allowed roots (DSH_ALLOWED_ROOTS)")
        if not is_document_owned(model, path=str(expected)):
            raise PermissionError(f"DEF-SEC-01: Document '{expected}' is not owned by current automation session. Operation refused.")
    else:
        # D-14: 导入操作的目标文件尚不存在，仅校验沙箱路径合法性
        if not validate_path_against_allowed_roots(str(expected)):
            raise PermissionError(f"Access denied: document path '{expected}' is outside allowed roots (DSH_ALLOWED_ROOTS)")
    for val_key in ('spec_path', 'step_path', 'output_path', 'replacement_path'):
        if val_key in values and values[val_key]:
            vp = str(values[val_key])
            if not validate_path_against_allowed_roots(vp):
                raise PermissionError(f"Access denied: {val_key} '{vp}' is outside allowed roots (DSH_ALLOWED_ROOTS)")

    # DEF-09: 默认禁用 PowerShell 桥接时，STEP 导入自动走已在 SW2026 验证通过的纯 COM LoadFile4 路径
    if action == 'import' and os.environ.get('DSH_ALLOW_NATIVE_PS_BRIDGE', '0').strip() != '1':
        step_p = str(values.get('step_path') or '')
        out_p = str(values.get('output_path') or '')
        if not step_p or not out_p:
            raise ValueError('step_path and output_path are required for STEP import')
        return _import_step_via_com(sw, step_p, out_p)

    install=Path(discover_installation('solidworks')['executable']).parent
    interop=next((p for p in [install/'api/redist',install] if (p/'SolidWorks.Interop.sldworks.dll').is_file()),None)
    if not interop: raise FileNotFoundError('Installed SOLIDWORKS PIA not found')
    payload=dict(process_id=int(get(sw,'GetProcessID')),source=str(expected),action=action,**values)
    request=json.dumps(payload,ensure_ascii=False,allow_nan=False)
    if len(request.encode('utf-8'))>MAX_NATIVE_REQUEST_BYTES: raise ValueError('Native request exceeds 1 MiB')
    if os.environ.get('DSH_ALLOW_NATIVE_PS_BRIDGE', '0').strip() != '1':
        raise PermissionError('NATIVE_SHELL_DISABLED: 外部 PowerShell 子进程桥接默认已禁用，请使用纯 COM 接口或显式设置 DSH_ALLOW_NATIVE_PS_BRIDGE=1')
    proc=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(Path(__file__).with_suffix('.ps1')),'-InteropRoot',str(interop)],input=request,capture_output=True,encoding='utf-8',errors='replace',timeout=240,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if proc.returncode: raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())
    return json.loads(proc.stdout.lstrip('\ufeff'))


def register_tools(mcp, connect, run_locked, response_enum):
    """注册固定操作集，沿用宿主进程绑定与操作锁。"""
    def run(params,action,**values):
        def op():
            sw,_=connect(wait_seconds=1)
            return invoke_native(sw,params.expected_document_path,action,**values)
        return run_locked(op,response_enum(params.response_format))

    @mcp.tool(name='solidworks_inspect_native_geometry',annotations={'readOnlyHint':True,'destructiveHint':False})
    def inspect(params:Target)->str:
        """读取实体名称、包围盒、体积、错误和组件变换，不保存。"""
        return run(params,'inspect')

    @mcp.tool(name='solidworks_build_round_sweeps',annotations={'readOnlyHint':False,'destructiveHint':False})
    def build(params:BuildInput)->str:
        """创建原生方程路径圆截面扫描及矩形拉伸；严格规格，无任意表达式，不保存。"""
        path=Path(params.spec_path)
        if not path.is_absolute(): raise ValueError('Absolute spec path required')
        spec=BuildSpec.model_validate_json(path.read_text(encoding='utf-8-sig'))
        return run(params,'build',dry_run=params.dry_run,spec=spec.model_dump())

    @mcp.tool(name='solidworks_import_step_part',annotations={'readOnlyHint':False,'destructiveHint':False})
    def import_step(params:ImportInput)->str:
        """导入 STEP 为新多实体零件，保存到新文件并恢复导入选项；不改源文件。"""
        src,dst=Path(params.step_path),Path(params.output_path)
        if not src.is_absolute() or not src.is_file() or src.suffix.lower() not in {'.step','.stp'}: raise ValueError('Existing absolute STEP path required')
        if not dst.is_absolute() or dst.exists() or dst.suffix.lower()!='.sldprt' or not dst.parent.is_dir(): raise ValueError('New absolute SLDPRT path in existing directory required')
        return run(params,'import',step_path=str(src),output_path=str(dst))

    @mcp.tool(name='solidworks_replace_component_preserving_transform',annotations={'readOnlyHint':False,'destructiveHint':False})
    def replace(params:ReplaceInput)->str:
        """按精确实例名替换一个固定组件，保留变换并校验其余组件；不保存。"""
        path=Path(params.replacement_path)
        if not path.is_absolute() or not path.is_file() or path.suffix.lower() not in {'.sldprt','.sldasm'}: raise ValueError('Existing absolute native component required')
        return run(params,'replace',component_name=params.component_name,replacement_path=str(path),configuration=params.configuration)

    @mcp.tool(name='solidworks_exclude_reviewed_bodies',annotations={'readOnlyHint':False,'destructiveHint':False})
    def exclude(params:DeleteInput)->str:
        """通过原生删除实体特征排除明确指定的实体，保留可编辑历史，不保存。"""
        if len(set(params.body_names))!=len(params.body_names): raise ValueError('Duplicate body name')
        return run(params,'exclude',body_names=params.body_names,feature_name=params.feature_name)
