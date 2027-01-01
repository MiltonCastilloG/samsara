# Testing a workflow without fooling yourself

Updated 2027-01-01. How to use the tool: [README](../README.md).

Eight rules for comparing versions of an agentic workflow. Each one is here because we got it wrong, or nearly did.

The numbers come from testing [Phos](https://github.com/MiltonCastilloG/phos) and its earlier forms: mostly four tasks in one private app, with one run per version. What those tests say about Phos itself is in [its decision record](https://github.com/MiltonCastilloG/phos/blob/main/docs/DECISIONS.md). The raw runs are private, so you can't check these numbers yourself.

## Before the run

**1. Run a plain session beside it, on the same main model.**
The workflow, led by a strong model, left 3.4 bugs per run. A plain session on a cheaper model left 7.5, which looks like a clear win. A plain session on the same strong model left 3.5.

**2. Change one thing at a time, and save the exact prompt and rules.**
Some of our best results came from runs where the model and the planning changed together. We still can't say which one helped.

**3. Write down what you expect, and what would change your mind.**
Do it before you see a result. Afterwards, almost any result can be made to fit.

## Reading the result

**4. Don't rank similar versions on one run.**
On the same task, one version went from 13% cheaper than another to 13% dearer when the brief was reworded. Treat small gaps as noise, or repeat the run.

**5. Use hidden tests, and doubt them too.**
The agent must never see them. But read a failure before you believe it: one result went from 0 to 27 of 28 once we fixed the tests, because they didn't fit how that version had set up its own. Passing them all proves little as well. One run did, and still had three real defects.

**6. Look for the same bugs in every run, before comparing scores.**
List the bugs found in any run of a task, then look for each one in all of them. In one round, all ten setups got the same correctness score on each task, while their bugs ran from 1 to 7 on one task and from 4 to 13 on another.

**7. Compare scores only from the same judge and rubric, and check the judge against yourself.**
The same code got 3.0, 3.5 and 3.9 from one model, as the sample and the rubric changed. The judge was also kinder to messy code than a person: 4.0 against 2.7. `src/golden.py` compares the judge with your own scores.

## Before you conclude

**8. Say what the test can't show.**
A few tasks from one app, run once each, give a hint and not a proof. "We saw no difference" doesn't mean there is none.

## In short

| Question | Trust most | Trust least |
|---|---|---|
| Is the result right? | Hidden tests you have read, and the same bugs looked for in every run | The agent's own report |
| Is version A better than B? | The same gap, several times | One run each |
| Did the workflow help? | A plain session on the same model | A plain session on another model |
| Is the code good? | Your own reading | A single judge score |
