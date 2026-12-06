# Wren threat model

The [Threat Dragon model](New%20Threat%20Model.json) contains the full threat descriptions and proposed mitigations. Arrows show how data moves. Each diagram groups components by the trust boundary recorded in the model.

## Conversation, identity and persistence

```mermaid
flowchart LR
    subgraph group0["Workstation"]
        n0["Developer"]
        n1("Wren agent and front end")
        n3[("Session history")]
        n4[("Plan credentials")]
        n5[("Project steering and memory")]
    end
    subgraph group1["Model provider"]
        n2["Model provider"]
    end
    n0 <-->|Prompts / decisions| n1
    n5 -->|Project context| n1
    n1 <-->|Save / resume| n3
    n1 <-->|Load / refresh| n4
    n1 <-->|Context / replies| n2
```

| Component | Threat | Severity | Status |
| --- | --- | --- | --- |
| Wren agent and front end | Long-running turns consume provider quota | Medium | Open |
| Model provider | Private project content reaches the provider | High | Open |
| Session history | Sensitive tool results persist | High | Open |
| Session history | An incomplete transcript can obscure actions | Medium | Open |
| Plan credentials | Login callback is associated with the wrong identity | High | Mitigated |
| Project steering and memory | Project instructions steer later turns | High | Open |

## Tool execution and permission boundaries

```mermaid
flowchart LR
    subgraph group0["Wren and workspace"]
        n0("Tool registry and permissions")
        n1("Wren agent")
        n2[("Project files")]
        n3("Shell runner")
    end
    subgraph group1["External tool or service"]
        n4("Local MCP server")
        n5["GitHub.com"]
    end
    n1 <-->|Tool call / result| n0
    n0 <-->|Read / edit| n2
    n0 <-->|Command / output| n3
    n0 <-->|Arguments / results| n4
    n0 <-->|Read / response| n5
```

| Component | Threat | Severity | Status |
| --- | --- | --- | --- |
| Project files | Project changes run later with developer privileges | High | Open |
| Shell runner | Host execution exceeds workspace authority | High | Open |
| Local MCP server | Configured server starts with user authority | High | Open |
| GitHub.com | Remote issue content influences tool selection | Medium | Open |
