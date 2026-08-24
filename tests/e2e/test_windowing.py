"""Teste de fumaça do visualizador Cornerstone no navegador: cobre o fluxo
que os testes unitários não alcançam (JS real rodando num browser real),
com foco no ponto que já quebrou silenciosamente antes — a navegação de
cortes na roda do mouse (ver histórico do fix em templates/series.html)."""
from __future__ import annotations

from playwright.sync_api import sync_playwright

from .conftest import login

SERIES_ID = "series-00001"  # amostra com 267 cortes: dá pra ver a legenda mudar


def test_wheel_scroll_navigates_slices(live_server):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            login(page, live_server)
            page.goto(f"{live_server}/series/{SERIES_ID}")
            page.click("#thumb-grid .thumb")
            page.wait_for_selector("#lightbox:not([hidden])")
            # inicialização do Cornerstone3D (WebGL) é assíncrona
            page.wait_for_selector("#lb-cs-element:not([hidden])", timeout=15000)
            page.wait_for_timeout(1500)

            before = page.text_content("#lb-caption")

            box = page.locator("#lb-cs-element").bounding_box()
            page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            page.mouse.wheel(0, 200)
            page.wait_for_timeout(500)

            after = page.text_content("#lb-caption")
            assert before != after, "roda do mouse não navegou para outro corte"
        finally:
            browser.close()


def test_windowing_preset_updates_hud(live_server):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1400, "height": 900})
            login(page, live_server)
            page.goto(f"{live_server}/series/{SERIES_ID}")
            page.click("#thumb-grid .thumb")
            page.wait_for_selector("#lb-cs-element:not([hidden])", timeout=15000)
            page.wait_for_timeout(1500)

            page.click('[data-preset="bone"]')
            page.wait_for_timeout(300)
            assert page.text_content("#lb-hud-values") == "WW 2000 · WL 500"
        finally:
            browser.close()
