"""Static screening, explicit host-bridge admission, and source-review identity checks."""
import ast
import hashlib

FORBIDDEN_METHODS = {'contiguous', 'clone', 'copy_', 'fill_', 'zero_', 'flatten',
                     'reshape', 'to', 'cpu', 'cuda', 'numpy', 'resolve_conj', 'resolve_neg'}
TORCH_METADATA = {'empty', 'empty_like', 'empty_strided', 'device', 'dtype', 'is_tensor',
                  'Tensor', 'Size', 'finfo', 'iinfo', 'numel', 'get_default_dtype',
                  'broadcast_shapes', 'view_as_real', 'view_as_complex', '_C._is_alias_of',
                  'npu.device_count', 'npu.get_device_properties',
                  'autograd._profiler_enabled'}
NPU_METADATA = {'npu.current_stream', 'npu.current_device', 'npu.device_count',
                'npu.get_device_properties', 'npu.get_device_name', 'npu.set_device',
                'npu.is_available', 'npu.Event', 'npu.Stream', 'npu.stream',
                '_C._npu_getCurrentRawStreamNoWait', '_C._npu_getCurrentRawStream'}
C_BRIDGE = {'_cuda_getCurrentRawStream', '_cuda_getCurrentRawStreamNoWait',
            '_npu_getCurrentRawStream', '_npu_getCurrentRawStreamNoWait',
            '_cuda_getCurrentStream', '_npu_getCurrentStream',
            '_cuda_setDevice', '_npu_setDevice', '_cuda_getDevice', '_npu_getDevice',
            '_cuda_getCompiledVersion', '_cuda_getRuntimeVersion',
            '_cuda_isDriverSufficient', '_cuda_getDeviceProperties', '_npu_getDeviceProperties',
            '_cuda_synchronize', '_npu_synchronize'}


def _issue_kind(name, attr):
    """Classify one call: None (allowed metadata), bridge, or forbidden.

    A bridge is a host/runtime call that may be admitted only by an exact
    reviewed declaration.  Kernel-internal PyTorch calls and forbidden host
    computation or data movement are never waivable.
    """
    if name in {'eval', 'exec', '__import__'} or name.startswith(('ctypes.', 'subprocess.', 'acl.')):
        return 'forbidden'
    if attr in FORBIDDEN_METHODS:
        return 'forbidden'
    if name.startswith('torch.'):
        tail = name.removeprefix('torch.')
        if tail in TORCH_METADATA or tail.startswith(('npu.current_', 'cuda.current_')):
            return None
        if tail.startswith('_C.'):
            return 'bridge_candidate' if tail[3:] in C_BRIDGE else 'forbidden'
        if tail.startswith(('cuda.', 'npu.')):
            return 'bridge_candidate'
        return 'forbidden'
    if name.startswith('torch_npu.'):
        tail = name.removeprefix('torch_npu.')
        if tail in NPU_METADATA:
            return None
        if tail.startswith('_C.'):
            return 'bridge_candidate' if tail[3:] in C_BRIDGE else 'forbidden'
        if tail.startswith('npu.'):
            return 'bridge_candidate'
        return 'forbidden'
    return None


def inspect_text(text):
    tree = ast.parse(text)
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                aliases[item.asname or item.name.split('.')[0]] = item.name
        elif isinstance(node, ast.ImportFrom):
            for item in node.names:
                aliases[item.asname or item.name] = (node.module or '') + '.' + item.name

    def canonical(node):
        name = ast.unparse(node)
        root, separator, rest = name.partition('.')
        return aliases.get(root, root) + (separator + rest if separator else '')

    issues, kernels, calls = [], [], set()
    class Visitor(ast.NodeVisitor):
        def visit_FunctionDef(self, node):
            if any(canonical(d.func if isinstance(d, ast.Call) else d) == 'triton.jit'
                   for d in node.decorator_list):
                kernels.append(node.name)
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Call) and canonical(sub.func).startswith('torch.'):
                        issues.append({'line': sub.lineno, 'call': canonical(sub.func),
                                       'kind': 'kernel_torch_call', 'waivable': False,
                                       'reason': 'PyTorch call inside a kernel cannot be waived'})
                return
            self.generic_visit(node)

        def visit_Call(self, node):
            name = canonical(node.func)
            calls.add(name)
            attr = node.func.attr if isinstance(node.func, ast.Attribute) else None
            kind = _issue_kind(name, attr)
            if kind == 'bridge_candidate':
                issues.append({'line': node.lineno, 'call': name, 'kind': kind, 'waivable': True,
                               'reason': 'Host/runtime bridge call requires an exact reviewed_host_bridges declaration'})
            elif kind == 'forbidden':
                issues.append({'line': node.lineno, 'call': name, 'kind': kind, 'waivable': False,
                               'reason': 'Host computation, data movement, or external execution cannot be waived by a bridge declaration'})
            self.generic_visit(node)
    Visitor().visit(tree)
    return {'source_sha256': hashlib.sha256(text.encode('utf8')).hexdigest(), 'issues': issues,
            'triton_kernels': kernels, 'host_calls': sorted(calls), 'static_passed': not issues,
            'bridge_candidates': [issue for issue in issues if issue.get('kind') == 'bridge_candidate'],
            'admission': 'review_required', 'scope': 'AST screening of known entry points, not a complete execution-path proof'}


def _declaration_line(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _declaration_reason(declaration: dict) -> str:
    for key in ('reason', 'justification', 'finding', 'note'):
        value = declaration.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ''


def admit(text, review):
    result = inspect_text(text)
    if review.get('source_sha256') != result['source_sha256']:
        raise ValueError('Review record belongs to different submitted source')
    if review.get('status') != 'reviewed_strict_triton' or not all(
            review.get(key) is True for key in ['all_branches_reviewed', 'dependencies_reviewed']):
        raise ValueError('Missing full execution-path review for strict Triton')
    declared = review.get('reviewed_host_bridges') or review.get('host_bridges') or review.get('bridges') or []
    if not isinstance(declared, list):
        raise ValueError('reviewed_host_bridges must be a list')
    used = set()
    accepted, unresolved = [], []
    for issue in result['issues']:
        if issue.get('kind') != 'bridge_candidate' or not issue.get('waivable'):
            unresolved.append(issue)
            continue
        issue_line = _declaration_line(issue.get('line'))
        issue_call = str(issue.get('call') or '')
        matched = None
        for index, declaration in enumerate(declared):
            if index in used or not isinstance(declaration, dict):
                continue
            if _declaration_line(declaration.get('line')) != issue_line:
                continue
            if str(declaration.get('call') or '').strip() != issue_call:
                continue
            reason = _declaration_reason(declaration)
            if not reason:
                continue
            matched = (index, declaration, reason)
            break
        if matched is None:
            unresolved.append(dict(issue, required_declaration={
                'line': issue.get('line'), 'call': issue.get('call'),
                'reason': 'explain why this host/runtime bridge performs no target device computation',
            }))
            continue
        index, declaration, reason = matched
        used.add(index)
        accepted.append({'line': issue.get('line'), 'call': issue_call, 'kind': issue.get('kind'),
                         'review_reason': reason, 'declaration': declaration})
    if unresolved:
        detail = '; '.join(
            f"line {issue.get('line')}: {issue.get('call')} ({issue.get('kind')})"
            for issue in unresolved)
        raise ValueError(
            'Candidate has unresolved static risks: ' + detail +
            '. Declare each bridge_candidate call in reviewed_host_bridges as {line, call, reason}; '
            'kernel-internal PyTorch calls and forbidden calls cannot be waived.')
    result['admission'] = 'review_bound'
    result['accepted_bridges'] = accepted
    result['unused_bridges'] = [declaration for index, declaration in enumerate(declared)
                                if index not in used]
    result['unresolved_issues'] = []
    return result
