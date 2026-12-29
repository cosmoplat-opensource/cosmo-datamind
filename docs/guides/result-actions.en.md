# Start actions from results

[中文](result-actions.md)

When a question returns a list of machines or orders, you can select some of the rows and start an action on them without copying IDs by hand. Before the action starts, the current state of each object is checked against the database.

## Set conditions on an action

In the action center, create an action type or edit one that you created:

1. Enter the table that holds the objects as the bound table. It needs a primary key, which is used to find each row.
2. Add conditions, for example `status` equals "stopped". There can be up to 8, and all of them must be met.
3. An empty column meets no condition except "is empty".

Changing the conditions requires the name of the person making the change, and the change is kept in the action records. The conditions of built-in actions cannot be changed.

## Select, check and start

If a result contains the primary key of a table that an action is bound to, "Start an action on these results" appears below it. A column of another table also works when the ontology has a verified relation from it to the primary key, such as the machine ID in a downtime record. Renamed or calculated columns are not treated as keys.

1. Choose the action and tick the objects, up to 50 at a time.
2. Click "Check state and try". The page shows the current state of each object, which conditions are not met, and whether submitting would send the action for approval, call an executor or only save a record. This step writes no record and calls no executor.
3. When every object is ready, click "Next: fill in parameters", enter the parameters and the operator, and submit.

State is checked again on submission. A high-risk action goes to approval, and state is checked once more at the moment of approval. If it changed while waiting, the request cannot be approved and has to be denied and submitted again. The action record keeps the primary key of each object and the state that was seen.

## API and MCP

| Endpoint | What it does |
| --- | --- |
| `POST /api/action/targets` | Takes the SQL and the column names of a result, returns the actions that can be started and which column is the key |
| `POST /api/action/check` | Trial run. Checks the objects and says what submitting would do |
| `POST /api/action/invoke` | Starts the action. Give the primary keys in `objects` |

The MCP tool `invoke_action` also accepts `objects`. An action with conditions is refused without it. If an executor is configured, `objects` is included in the request it receives.

## Limits

- For an external database, state is checked against the local copy, so it is only as recent as the copy. For actions that matter, refresh the data first and let the executor confirm the state in the business system.
- Conditions look at columns of the bound table only, not at other tables.
- Operators and approvers are still names or employee IDs that people type in. There is no company sign-in.
