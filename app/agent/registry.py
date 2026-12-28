"""Tools the model can call: a name, a description, a Pydantic schema for the arguments, and a function."""
import logging
from typing import Any, Callable, Dict, List, Optional, Type

from pydantic import BaseModel, ValidationError

from app.logs import log_failure

logger = logging.getLogger(__name__)


class Tool:
    def __init__(self, name: str, description: str, args_schema: Type[BaseModel], func: Callable[..., Any]):
        self.name, self.args_schema, self.func = name, args_schema, func
        self.spec = {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {"required": [], **_clean_schema(_inline(args_schema.model_json_schema()))},
            },
        }


def _inline(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Puts nested models where they are used. Behind a $ref the models don't see their fields, and leave them out."""
    models = schema.pop("$defs", {})

    def fill(node: Any) -> Any:
        if isinstance(node, list):
            return [fill(n) for n in node]
        if not isinstance(node, dict):
            return node
        return fill(models[node["$ref"].rsplit("/", 1)[-1]]) if "$ref" in node else {k: fill(v) for k, v in node.items()}
    return fill(schema)


def _clean_schema(schema: Any) -> Any:
    """Drops titles and empty defaults, and turns 'X or null' into X, which Groq's tool use expects."""
    if isinstance(schema, list):
        return [_clean_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    cleaned: Dict[str, Any] = {}
    for key, value in schema.items():
        if (key == "title" and isinstance(value, str)) or (key == "default" and value is None):
            continue
        if key == "anyOf":
            options = [item for item in value if item.get("type") != "null"]
            if len(options) == 1:
                cleaned.update(_clean_schema(options[0]))
            else:
                cleaned[key] = _clean_schema(options)
            continue
        cleaned[key] = _clean_schema(value)
    return cleaned


class ToolRegistry:
    def __init__(self):
        self._tools: Dict[str, Tool] = {}

    def register_tool(self, name: str, description: str, args_schema: Type[BaseModel]):
        """Decorator. The function gets user_id plus the validated arguments."""
        def decorator(func: Callable[..., Any]):
            if name in self._tools:
                raise ValueError(f"Tool '{name}' is already registered.")
            self._tools[name] = Tool(name, description, args_schema, func)
            return func
        return decorator

    def names(self) -> List[str]:
        return list(self._tools)

    def specs(self, names) -> List[Dict[str, Any]]:
        return [t.spec for t in self._tools.values() if t.name in names]

    def execute(self, name: str, arguments: Optional[Dict[str, Any]], user_id: int) -> Any:
        """Runs a tool. Failures come back as a result the model can act on. Logs never hold the user's text."""
        tool = self._tools.get(name)
        if not tool:
            return {"success": False, "message": f"There is no tool '{name}'."}
        logger.info(f"Tool {name}({', '.join(sorted(arguments or {}))})")
        try:
            args = tool.args_schema(**(arguments or {})).model_dump()
            return tool.func(user_id=user_id, **args)
        except ValidationError as e:
            problems = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors())
            return {"success": False, "message": f"Wrong arguments. {problems}"}
        except ValueError as e:  # raised by the services with a message meant to be read
            return {"success": False, "message": str(e)}
        except Exception as e:
            log_failure(logger, f"Tool {name} failed", e)
            return {"success": False, "message": "That failed on the server. Nothing was changed by this call."}


registry = ToolRegistry()
