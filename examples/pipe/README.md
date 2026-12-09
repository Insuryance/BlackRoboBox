# Any language, any robot: `rbb pipe`

`rbb pipe` reads one JSON object per line on stdin, so a C++, Rust, Go or
PLC gateway process can feed the black box without a Python binding.

```text
{"channel": "/motor/3", "t": 1760000000.125, "data": {"temp_c": 71.5, "current_a": 4.2}}
{"trigger": "operator_button", "message": "operator reported smoke", "severity": "major"}
```

`t` is optional (seconds since epoch, float); `data` is any JSON value.

```bash
./my_robot_controller | rbb pipe --config motor.yaml
```

Try it with the included fake controller:

```bash
python examples/pipe/fake_controller.py | rbb pipe --config examples/pipe/motor.yaml
```
