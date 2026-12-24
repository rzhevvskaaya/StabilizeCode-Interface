# StabilizeCode — Web Interface

A local web application built on top of the LLM code generation and stabilization pipeline. It provides an interactive interface for submitting tasks, monitoring the escalation process in real time, analyzing metrics, reviewing execution history, comparing runs, and running benchmarks.

### Features

-  Create coding tasks using predefined examples or custom specifications, including function names and pytest tests.
-  Track the full escalation process: Supervisor → Base Model → AutoCrit / Attenuation → Oracle.
-  Monitor entropy, Wmax, and ES metrics throughout execution.
-  Store previous runs in a local SQLite database.
-  Compare the results and metrics of two executions.
-  Export execution results in JSON, CSV, and Markdown formats.
-  Run local benchmarks, custom task sets, and HumanEval directly from the interface.
-  Retry failed tasks with additional user-provided instructions.
-  Inspect generated code for every attempt and copy or download the final solution as a `.py` file.

### Quick Start

```bash
pip install -r requirements.txt
python serve.py
```

The application will be available at:

[http://127.0.0.1:8000](http://127.0.0.1:8000)

### Using the Interface

1.  Configure the API base URL, model, and API key (stored locally in `.env`). Adjust pipeline thresholds and use the Test Connection button to verify connectivity.
2.  Select a predefined example or enter a custom task description, function name, and pytest tests (using imports such as `from solution import ...`).
3.  Monitor the escalation process in real time, explore metric charts, inspect the code generated at each attempt, and access the final solution using Copy or Download `.py`.
4.  Search and filter previous executions, then select two runs for side-by-side comparison.
5.  Run local benchmarks, custom tasks from `tasks.json`, or HumanEval.

### Web Interface Architecture

| Component | Description |
|---|---|
| `webapp/server.py` | FastAPI server with Server-Sent Events (SSE) |
| `webapp/runner.py` | Background execution queue with one active run at a time |
| `webapp/db.py` | SQLite database management (`data/stabilizecode.db`) |
| `webapp/static/index.html` | Frontend interface with no external dependencies |

The pipeline in `stabilization_loop/pipeline.py` has been extended with two optional parameters: `on_event` and `should_stop`, enabling real-time event streaming and execution control.

The original CLI interface (`run.py`) remains backward-compatible.

### Running Interface Tests

The web interface tests use a mocked LLM client and do not require network access.

```bash
pip install -r requirements-dev.txt
pytest webapp_tests --cov=webapp
```

---

# llm-codegen-pipeline

A multi-agent pipeline for automated Python code generation, validation, and verification.

The project explores code generation stabilization strategies: how to detect generation degradation and recover reliable, correct outputs without manual intervention.

## Pipeline Architecture

The pipeline consists of several specialized agents and components, each responsible for a specific stage of the generation and verification process.

| Component | File | Responsibility |
|---|---|---|
| **Supervisor** | `supervisor.py` | Profiles the task, estimates its complexity (`entropy_est`, `wmax_est`, `es_score`), and determines the `token_budget`. |
| **Context Agent** | `context.py` | Optionally reads project files and injects relevant context into the prompt. |
| **Base Model** | `agents.py` | Generates the initial code solution. |
| **Validation** | `validation.py` | Extracts generated code, checks syntax, verifies the target symbol, and runs pytest tests. |
| **AutoCrit** | `agents.py` | Iteratively refines the generated solution using test failure summaries. |
| **Attenuation** | `agents.py` | Activates when `wmax ≥ 0.85` to break stalled reasoning by adjusting generation temperature and prompts. |
| **Oracle** | `agents.py` | Provides a final recovery attempt after the stabilization cycles are exhausted. |
| **Metrics** | `metrics.py` | Tracks entropy, Wmax, ES score, and stabilization cycle counters. |

### Escalation Workflow (`pipeline.py`)

1. **Supervisor** analyzes the task, estimates its complexity, and assigns the execution parameters.
2. **Base Model** generates the initial solution, which is then validated by running the associated tests.
3. If validation fails, the pipeline performs up to three stabilization cycles:
   - **AutoCrit** handles standard failures by refining the solution based on test feedback.
   - **Attenuation** is activated when `wmax ≥ 0.85`, attempting to recover from stalled generation through changes to the generation parameters and prompt.
4. If the solution remains incorrect or the same error persists after stabilization, the pipeline invokes **Oracle** for a final recovery attempt.
5. All execution metrics are collected in `PipelineMetrics` and included in the resulting report.

## Project Structure

```text
stabilization_loop/
    config.py           # Thresholds, LLM client, and .env loading
    supervisor.py       # Task complexity estimation
    agents.py           # Base Model, AutoCrit, Attenuation, and Oracle
    validation.py       # Code extraction and pytest validation
    humaneval_eval.py   # HumanEval task evaluation
    reasoning.py        # Reasoning-model output cleanup
    pipeline.py         # run_pipeline()
    llm.py              # LLM client wrapper
    metrics.py          # Pipeline metrics

benchmarks/
    humaneval.py        # HumanEval task loader
    mbpp.jsonl          # MBPP dataset
    tasks.json          # Custom benchmark task set

tasks/
    registry.py         # Four predefined tasks for quick testing

experiments/
    analyze_metrics.py  # JSON report analysis

tests/                  # Pytest tests, organized by task

run.py                  # Main entry point (HumanEval / benchmarks / single task)
run_custom_tasks.py     # Run custom tasks from tasks.json
```

## Requirements

- Python 3.10+
- Access to an OpenAI-compatible API endpoint
- A valid API key and API base URL

## Installation

Clone the repository and navigate to the project directory.

Create and activate a virtual environment:

```bash
python -m venv .venv

# Windows
.venv\Scripts\activate

# Linux / macOS
source .venv/bin/activate
```

Install the required dependencies:

```bash
pip install -r requirements.txt
```

### Additional Dependencies for Benchmarks

To run HumanEval benchmarks, install the additional dependencies:

```bash
pip install -r requirements-benchmark.txt
```

## Configuration

Create a local `.env` file from the provided example:

```bash
# Windows
copy .env.example .env

# Linux / macOS
cp .env.example .env
```

Configure your API credentials and model in `.env`:

```env
LLM_API_KEY=your-api-key
LLM_BASE_URL=https://your-api-endpoint
MODEL=your-model-name
```

Make sure your API endpoint is compatible with the configured LLM client.

## Usage

### Run a Single Task

Execute one of the four predefined tasks from the local task registry:

```bash
python run.py --task 1
```

### Run the Full Local Benchmark

Execute all tasks in the local benchmark and save the results:

```bash
python run.py --benchmark --save-report output/benchmark_report.json
```

### Run HumanEval

Evaluate the first N tasks from the HumanEval dataset:

```bash
python run.py --humaneval --humaneval-limit 10
```

### Run Custom Tasks

Execute custom tasks defined in `benchmarks/tasks.json`:

```bash
# Run all tasks
python run_custom_tasks.py --tasks benchmarks/tasks.json

# Run a specific task
python run_custom_tasks.py --tasks benchmarks/tasks.json --task-id T001

# Run all tasks and save the results
python run_custom_tasks.py --tasks benchmarks/tasks.json --save-report output/report.json
```

## Configuration Parameters (`config.py`)

The following parameters control the pipeline's stabilization and escalation behavior.

| Parameter | Default Value | Description |
|---|---|---|
| `WMAX_THRESHOLD` | `0.85` | Threshold for switching from AutoCrit to Attenuation. |
| `MAX_STAB_CYCLES` | `3` | Maximum number of stabilization cycles. |
| `MIN_TOKEN_BUDGET` | `512` | Minimum token budget for generation. |
| `REASONING_MODEL_MIN_TOKEN_BUDGET` | `2048` | Minimum token budget for reasoning models to prevent output truncation. |
| `ES_STAB_TRIGGER` | `0.45` | ES threshold for triggering stabilization. Currently defined but not used for escalation, which is driven by test results. |
| `ES_ORACLE_TRIGGER` | `0.75` | ES threshold for invoking Oracle. |

## Programmatic Usage

The pipeline can also be integrated directly into Python projects:

```python
from stabilization_loop import run_pipeline
from tasks.registry import TASK_REGISTRY

result = run_pipeline(task_spec=TASK_REGISTRY[1])

print(result["success"], result["metrics"].summary())
```

The `run_pipeline()` function accepts a task specification and returns the execution result, including the success status and collected pipeline metrics.

## Analyzing Results

Use the provided analysis script to inspect a benchmark report:

```bash
python experiments/analyze_metrics.py output/benchmark_report.json
```

This script helps analyze pipeline performance and the collected execution metrics.