# grants

The `permissions` check of golden-tape for Blood manifests, written in Blood. One small program, no Python needed.
An experiment: Blood is pre-alpha, and `golden-tape` itself does not use this.

```bash
blood build --release -o grants        # Blood 0.0.30
./grants facts DIR                     # what every package, dependency and grant may do
./grants check OLD NEW                 # what may do more in NEW than in OLD; exit code 1 when there is any
```

It gave the same output as the Python version, byte for byte, on 191 real manifests and on 3000 damaged ones
(1 January 2027), both for `facts` and for `check`.
