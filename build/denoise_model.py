"""Makes app/denoise_models/denoise.onnx from the published RawNIND model.

  python3 build/denoise_model.py model_linear.onnx app/denoise_models/denoise.onnx      (needs: pip install onnx)

model_linear.onnx is in rawdenoise-nind.dtmodel (a zip) from
https://github.com/darktable-org/darktable-ai/releases (version 1.0, sha256 53161dc2...357e7).

Two changes, neither of which alters what the network computes beyond float16 rounding of its weights:
* The original's values grow to about 3e9 inside the network, and its output has an arbitrary negative scale.
  That overflows the float16 used by the Mac's GPU and Neural Engine. Every layer is rescaled here so its values
  stay small, and so the output has the same brightness as the input.
* The weights are stored as float16, which halves the file.
"""
import sys

import numpy as np
import onnx
from onnx import helper, numpy_helper as nh

OUT_GAIN = -3.16e-10    # input / output of the original, measured on real photos
TARGET = 8.0            # typical largest value after each layer


def main(src: str, dst: str) -> None:
    import onnxruntime as ort
    m = onnx.load(src)
    g = m.graph
    w = {i.name: nh.to_array(i).astype(np.float64) for i in g.initializer}

    # largest value of every layer, on smooth and noisy test input
    probe = onnx.ModelProto()
    probe.CopyFrom(m)
    convs = [n for n in g.node if n.op_type in ("Conv", "ConvTranspose")]
    have = {o.name for o in g.output}
    probe.graph.output.extend(onnx.ValueInfoProto(name=n.output[0]) for n in convs if n.output[0] not in have)
    rng = np.random.default_rng(0)
    ramp = np.linspace(0, 1, 512, dtype=np.float32)
    x = np.stack([np.tile(ramp, (512, 1)), np.tile(ramp[:, None], (1, 512)), np.tile(ramp[::-1], (512, 1))])
    x = np.clip(0.6 * x + rng.normal(size=x.shape) * 0.08, 0, 1).astype(np.float32)[None]
    names = [n.output[0] for n in convs]
    peak = dict(zip(names, (float(np.abs(v).max()) for v in
                            ort.InferenceSession(probe.SerializeToString()).run(names, {"input": x}))))

    # scale[t]: tensor t of the new network = scale * t of the original (one value per channel block)
    scale: dict[str, list[tuple[int, float]]] = {"input": [(3, 1.0)]}
    for n in g.node:
        if n.op_type in ("Conv", "ConvTranspose"):
            k, b = w[n.input[1]], w[n.input[2]]
            per_in = np.concatenate([np.full(c, s) for c, s in scale[n.input[0]]])
            s = OUT_GAIN if n.output[0] == "output" else TARGET / peak[n.output[0]]
            in_axis = 1 if n.op_type == "Conv" else 0
            k = k / per_in.reshape([-1 if a == in_axis else 1 for a in range(4)]) * s
            w[n.input[1]], w[n.input[2]] = k, b * s
            scale[n.output[0]] = [(k.shape[1 - in_axis], s)]
        elif n.op_type in ("LeakyRelu", "MaxPool"):     # both keep a positive scale
            scale[n.output[0]] = scale[n.input[0]]
        elif n.op_type == "Concat":
            scale[n.output[0]] = [e for i in n.input for e in scale[i]]
        else:
            raise SystemExit(f"unexpected layer {n.op_type}")

    casts = []
    del g.initializer[:]
    for name, v in w.items():
        g.initializer.append(nh.from_array(v.astype(np.float16), name + "_f16"))
        casts.append(helper.make_node("Cast", [name + "_f16"], [name], to=onnx.TensorProto.FLOAT))
    nodes = list(g.node)
    del g.node[:]
    g.node.extend(casts + nodes)
    # lets every version of the app share one prepared copy for the Mac's graphics chip; change it with the model
    m.metadata_props.add(key="COREML_CACHE_KEY", value="spektraRawNIND1")
    onnx.checker.check_model(m)
    onnx.save(m, dst)

    a = ort.InferenceSession(src).run(None, {"input": x})[0] * OUT_GAIN
    b = ort.InferenceSession(dst).run(None, {"input": x})[0]
    print(f"largest difference {np.abs(a - b).max():.5f}, output range {b.min():.3f} to {b.max():.3f}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
