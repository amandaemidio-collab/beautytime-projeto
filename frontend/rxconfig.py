import os

import reflex as rx

from frontend.theme import RADIX_ACCENT

config = rx.Config(
    app_name="frontend",
    # Em produção, o frontend precisa saber onde está o backend Reflex.
    # Defina REFLEX_API_URL no ambiente (ex.: https://api.seu-dominio.com.br).
    # Localmente, o padrão http://localhost:8000 continua valendo.
    api_url=os.environ.get("REFLEX_API_URL", "http://localhost:8000"),
    plugins=[
        rx.plugins.SitemapPlugin(),
        rx.plugins.TailwindV4Plugin(),
        rx.plugins.RadixThemesPlugin(
            theme=rx.theme(
                appearance="light",
                has_background=True,
                radius="large",
                accent_color=RADIX_ACCENT,
            )
        ),
    ]
)