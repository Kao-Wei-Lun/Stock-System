"""Delivery-body preparation kept separate from SMTP transport."""

from __future__ import annotations

from dataclasses import dataclass

from .rendering import markdown_to_email_html, markdown_to_plain_text
from .scope import stock_only_markdown


@dataclass(frozen=True)
class DeliveryBodies:
    plain_text: str
    html_text: str
    full_html_text: str | None = None


def build_delivery_bodies(
    markdown_report: str, *, title: str, context: dict | None = None
) -> DeliveryBodies:
    # Cached previews and legacy AI files must obey the current report scope too.
    markdown_report = stock_only_markdown(markdown_report)
    if context is not None:
        from .brief_report_view import render_report_brief
        from .full_report_view import render_full_report

        plain, html = render_report_brief(title=title, context=context, markdown=markdown_report)
        full = render_full_report(markdown_report, title=title, context=context).replace(
            "</head>", '<meta name="quantvision-report-presentation" content="1">\n</head>', 1
        )
        return DeliveryBodies(plain, html, full)
    return DeliveryBodies(
        plain_text=markdown_to_plain_text(markdown_report),
        html_text=markdown_to_email_html(markdown_report, title=title),
    )
