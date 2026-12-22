"""Keep the archived WSGI source exact while checking the moving native boundary."""
import ast
from hashlib import sha256

SERVER_ARCHIVE = "tests/fixtures/long_silent_predecessor_b1373c3/server.py"
SHA256 = "b481020e50b6890113bcfac853f5382d745f476d5ee5596b0af35c204b09096e"


def _outside_dispatch(raw):
    tree = ast.parse(raw, type_comments=True)
    studio, = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Studio"]
    handler, = [node for node in studio.body if isinstance(node, ast.FunctionDef) and node.name == "_dispatch"]
    handler.body = [ast.Pass()]
    return ast.dump(tree, include_attributes=False)


def checked_retained_server(root):
    """Return the sealed predecessor bytes; only Studio._dispatch may differ now."""
    archive = root / SERVER_ARCHIVE
    if not archive.is_file() or archive.resolve() != archive:
        raise AssertionError("Missing regular immutable predecessor server")
    saved = archive.read_bytes()
    if sha256(saved).hexdigest() != SHA256:
        raise AssertionError("Immutable predecessor server source changed")
    current = (root / "cutline/server.py").read_bytes()
    if _outside_dispatch(current) != _outside_dispatch(saved):
        raise AssertionError("Current server changed outside the scoped WSGI dispatcher")
    return archive
