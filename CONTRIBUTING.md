# Contributing to PolyBot

Thank you for your interest in contributing to PolyBot! This document provides guidelines and information for contributors. Build, test and layout notes for coding agents (and humans) are in [`AGENTS.md`](AGENTS.md).

## Pick an issue

- All open work is on the Cryptuon roadmap board: https://github.com/orgs/cryptuon/projects/1
- Labels: [`good first issue`](https://github.com/cryptuon/polybot/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22) (small and self-contained), [`help wanted`](https://github.com/cryptuon/polybot/issues?q=is%3Aissue+is%3Aopen+label%3A%22help+wanted%22) (maintainers would welcome a PR), [`agent-ready`](https://github.com/cryptuon/polybot/issues?q=is%3Aissue+is%3Aopen+label%3Aagent-ready) (file pointers and "Done when" criteria, suitable for a coding agent).
- Comment on the issue to claim it before you start, keep each PR to one issue, and link it with `Fixes #N`.
- Questions go to [Q&A in Discussions](https://github.com/cryptuon/polybot/discussions/categories/q-a); design questions to [Ideas](https://github.com/cryptuon/polybot/discussions/categories/ideas).
- The organisation-wide guide is at https://github.com/cryptuon/.github/blob/main/CONTRIBUTING.md and the code of conduct at https://github.com/cryptuon/.github/blob/main/CODE_OF_CONDUCT.md.

## Getting Started

### Development Setup

1. **Clone the repository**
   ```bash
   git clone https://github.com/cryptuon/polybot
   cd polybot
   ```

2. **Install dependencies**
   ```bash
   # Install Python dependencies with uv (recommended)
   uv sync --extra dev

   # Or with pip
   pip install -e ".[dev]"
   ```

3. **Install frontend dependencies**
   ```bash
   cd frontend
   npm install
   cd ..
   ```

You do not need a wallet or any API keys to develop or run the tests. Never commit `.env` files or keys.

### Running Tests

```bash
# Run all tests (as CI does)
mkdir -p data && AUTH_ENABLED=false uv run pytest tests/

# Run with coverage
uv run pytest --cov=src/polybot --cov-report=html

# Run specific test file
uv run pytest tests/unit/services/test_executor_shadow.py -v
```

### Code Quality

```bash
# Linting
uv run ruff check src/ tests/

# Format check
uv run ruff format --check src/ tests/

# Type checking (advisory in CI until existing errors are fixed)
uv run mypy src/polybot/ --ignore-missing-imports
```

## How to Contribute

### Reporting Bugs

1. **Check existing issues** - Search [GitHub Issues](https://github.com/cryptuon/polybot/issues) first
2. **Create a new issue** with:
   - Clear title and description
   - Steps to reproduce
   - Expected vs actual behavior
   - Environment details (OS, Python version, etc.)

### Suggesting Features

1. **Check the roadmap** - Feature might already be planned
2. **Open a discussion** - For major features, discuss first
3. **Create an issue** with:
   - Use case description
   - Proposed solution
   - Alternatives considered

### Pull Requests

1. **Fork the repository**
2. **Create a feature branch**
   ```bash
   git checkout -b feature/my-feature
   ```
3. **Make your changes**
   - Write tests for new functionality
   - Update documentation if needed
   - Follow code style guidelines
4. **Run tests and linting**
   ```bash
   uv run pytest
   uv run ruff check src/ tests/
   uv run mypy src/polybot/
   ```
5. **Commit with clear messages**
   ```bash
   git commit -m "Add feature: brief description"
   ```
6. **Push and create PR**
   ```bash
   git push origin feature/my-feature
   ```

### PR Guidelines

- **One feature per PR** - Keep PRs focused
- **Write tests** - Cover new functionality
- **Update docs** - If behavior changes
- **Follow style** - Match existing code patterns
- **Add changelog entry** - For user-facing changes

## Code Style

### Python

- **Type hints** - Required for all functions
- **Docstrings** - Google style for public APIs
- **Line length** - 100 characters max
- **Imports** - Sorted with ruff

Example:
```python
async def process_signal(
    signal: Signal,
    executor: ExecutorService,
    *,
    validate: bool = True,
) -> OrderResult:
    """Process a trading signal.

    Args:
        signal: The trading signal to process.
        executor: Executor service instance.
        validate: Whether to validate before execution.

    Returns:
        Result of the order execution.

    Raises:
        ValidationError: If signal validation fails.
    """
    if validate:
        await signal.validate()
    return await executor.execute(signal)
```

### TypeScript/Vue

- **ESLint** - Follow Vue.js style guide
- **Components** - Single file components
- **Composition API** - Preferred over Options API

## Project Structure

```
polybot/
├── src/polybot/           # Main Python package
│   ├── api/               # FastAPI routes
│   ├── core/              # Core utilities
│   ├── db/                # Database stores
│   ├── models/            # Pydantic models
│   ├── plugins/           # AI plugins
│   ├── services/          # Background services
│   ├── strategies/        # Trading strategies
│   └── venues/            # Venue integrations
├── frontend/              # Vue.js dashboard
├── tests/                 # Test suite
├── documentation/         # MkDocs documentation
└── deploy/                # Deployment configs
```

## Adding a New Strategy

1. Create `src/polybot/strategies/my_strategy.py`
2. Inherit from `BaseStrategy`
3. Implement `scan()` and `should_exit()`
4. Register in `strategies/__init__.py`
5. Add tests in `tests/unit/strategies/test_my_strategy.py`
6. Document in `documentation/docs/user-guide/strategies/`

See [Custom Strategy Guide](https://docs.cryptuon.com/polybot/developer-guide/extending/custom-strategy/) for details.

## Adding an AI Plugin

1. Create `src/polybot/plugins/my_plugin.py`
2. Inherit from `AIModelPlugin`
3. Implement required methods
4. Register in plugin discovery
5. Add tests and documentation

See [AI Plugin Guide](https://docs.cryptuon.com/polybot/developer-guide/extending/ai-plugins/) for details.

## Releasing

Maintainers only. Move the `[Unreleased]` entries in `CHANGELOG.md` under a new `## [X.Y.Z] - YYYY-MM-DD` heading, bump the version in `pyproject.toml`, and merge that to `main`.
Then tag the merge commit `vX.Y.Z` and push the tag (`git tag vX.Y.Z && git push origin vX.Y.Z`).
The release workflow creates a draft GitHub Release with that `CHANGELOG.md` section as its notes, and fails if the section is missing.
Check the draft on the Releases page and publish it; publishing it starts `publish.yml`, which uploads the package to PyPI.

## Questions?

- **Discussions**: [GitHub Discussions](https://github.com/cryptuon/polybot/discussions)
- **Email**: contact@cryptuon.com
- **Security issues**: open an issue with the `security` label (findings are public on purpose while PolyBot is pre-launch); see [SECURITY.md](SECURITY.md) for the private option

## License

By contributing, you agree that your contributions will be licensed under the MIT License.
