from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from app import providers
from app.providers.email.base import Message

_templates = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=select_autoescape(),  # only in .html files
    undefined=StrictUndefined,
)


async def send(to: str, subject: str, template: str, **values: Any) -> None:
    text = _templates.get_template(f"{template}.txt").render(values)
    html = _templates.get_template(f"{template}.html").render(values)
    await providers.email_sender().send(Message(to, subject, text, html))
