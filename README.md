# tracer

Finds the root cause of an outage, and gets graded on whether it found the right one.

Work in progress. tracer runs against the services in [orbitops](https://github.com/Sakshi3027/orbitops): it breaks them on purpose, records what it broke, and checks its own answer against that.

```bash
pip install -e ".[dev]"
tracer faults                          # what it can break
tracer inject db-freeze --cloud aws    # break it for three minutes, then put it back
```
