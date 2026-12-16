# Work timestamp upgrade fixtures

These are exact pre-change template bytes from Eidos 3.4.0 and Harness 1.10.0,
captured before timestamped Work IDs were implemented. Existing release descriptors
remain the independent hash authority; tests refuse fixture bytes that do not match them.

Eidos fixture rendering replaces the project placeholder only where the original
installer did. The raw Harness validator fixture retains `{{EIDOS_TOOL_SHA256}}`;
historical rendering binds it to the Eidos 3.4.0 tool digest before hash comparison.
The unchanged source templates supply the remaining historical files, also checked
against every corresponding descriptor digest. Do not regenerate these fixtures
from newer templates or update historical descriptors to make a test pass.
