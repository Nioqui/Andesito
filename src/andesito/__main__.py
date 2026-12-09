import sys

if __name__ == "__main__":
    if len(sys.argv) > 1:  # python -m andesito <command> ...
        from andesito.cli import run

        run()
    else:  # no arguments: run the MCP server, as before
        from andesito.server import main

        main()
