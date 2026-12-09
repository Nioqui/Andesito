import sys

if __name__ == "__main__":
    if len(sys.argv) > 1:  # python -m comfyui_mcp <command> ...
        from comfyui_mcp.cli import run

        run()
    else:  # no arguments: run the MCP server, as before
        from comfyui_mcp.server import main

        main()
