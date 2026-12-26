"""An ordinary server on the official Python SDK: three tools and no mistake. The SDK reads "7" as the number 7."""

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("shop")


@mcp.tool()
def add(a: int, b: int) -> int:
    """Add two numbers"""
    return a + b


@mcp.tool()
def find_product(name: str, limit: int = 5) -> str:
    """Find a product by its name"""
    return f"no product called {name} in {limit}"


@mcp.tool()
def get_price(product_id: int) -> str:
    """The price of a product"""
    return f"product {product_id}: 5 euro"


if __name__ == "__main__":
    mcp.run()
