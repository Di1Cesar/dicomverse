import argparse

from app import create_app

app = create_app()


def main() -> None:
    parser = argparse.ArgumentParser(description="Sobe o visualizador DICOM.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument(
        "--dev",
        action="store_true",
        help=(
            "Usa o servidor de desenvolvimento do Flask (reloader/debugger) em vez do waitress. "
            "Testando login em HTTP puro (sem HTTPS) local: rode também com "
            "DICOM_VIEWER_HTTP_DEV=1, senão o navegador recusa o cookie de sessão."
        ),
    )
    args = parser.parse_args()

    if args.dev:
        app.run(debug=True, host=args.host, port=args.port, threaded=True)
    else:
        from waitress import serve

        serve(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
