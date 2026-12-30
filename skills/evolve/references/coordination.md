# Parallel agents and competing solutions

Delegate only where the host permits it and the task benefits. The coordinator owns
scope, priorities, the ledger, integration, evidence and delivery. Use the agents,
models and tools that actually exist.

## Investigation

Give each investigator one area, the user's outcome, the base revision, project
conventions, exclusions and the finding format. Repeat the rules on secrets and
instruction hierarchy; a child may not inherit them. Ask for evidence, confidence and
method. Read cited locations before accepting a finding. Two investigators on one
area need a reason, such as confirming a high-risk claim independently.

## Lanes

A lane is an isolated checkout of the project as it stands, uncommitted work
included. Separate conversations do not isolate files; lanes do.

```sh
evolve lane open --task E001 --name index --approach "Add a covering index"
evolve lane open --task E001 --name batch --approach "Batch the lookups"
evolve lane compare --task E001 -- <test command>
evolve lane take --lane E001-index
evolve lane close --lane E001-batch --reason "Same speed, twice the change"
```

Give each agent its lane path and approach, and tell it to edit only there. Use lanes
in two ways:

- **Parallel tasks.** One lane each, with agreed file ownership and interfaces.
  Settle shared schema or API changes before dependants build on them.
- **Competing solutions.** Two or three genuinely different approaches to one hard
  problem. Write the acceptance test in the project first: `compare` runs the
  project's copy of every test in every lane, so a lane cannot pass by weakening one.
  If the task changes tested behaviour, update that test in the project too. Choose by correctness, then
  by simplicity and fit. The ordering shown is not a verdict.

`take` merges into the working tree without committing, and writes nothing if the
same lines conflict. `close` keeps a patch. Record evidence after integration, since
results from a lane do not cover the combined source. Name ignored needs with
`--link`, and allow for the disk and build caches each lane costs.

Agents return a focused result, remaining concerns and the next action. They do not
write the ledger, push or merge beyond the user's permission.

## Review

Give a fresh reviewer the output of `context --task E001 --review`. It has the
problem, criteria, reach and diff, and leaves out your lessons and conclusions. Do not
let the implementer be the only judge of consequential work when a reviewer is
available. Vet findings before acting on them. Stop adding agents when another one
would bring no independent evidence.
