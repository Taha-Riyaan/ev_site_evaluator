"""Agent 2 (Site Resolver), stub. Maps the user's site to a grid bus.

For now (Orchestrator contract §2.2, §4.2, §4.3):
- developer mode: the bus is given and passed straight through (match_confidence 'exact')
- demo mode: a small table of invented demo locations maps a name to a bus ('illustrative')

The real Agent 2 replaces `agent2.resolver.resolve_site` with the same SiteRequest -> SiteResult contract.
"""
