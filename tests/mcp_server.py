from mcp.server import MCPServer

server = MCPServer("demo")


@server.tool()
def add(a: int, b: int) -> str:
    """Add two numbers."""
    return f"sum={a + b}"


@server.tool()
def fail() -> str:
    """Always fails."""
    raise ValueError("broken on purpose")


server.run()
