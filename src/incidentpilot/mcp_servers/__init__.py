"""MCP tool servers: the only way agents reach Prometheus, Loki, Alertmanager, Git and runbooks.

Each server is a separate process (stdio or Streamable HTTP) built on the official MCP Python
SDK. Agents never import these modules; they call the tools through the ToolPort, which the
MCP adapter implements (ADR-0012).
"""
