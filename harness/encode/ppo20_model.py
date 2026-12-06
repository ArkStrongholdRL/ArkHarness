"""Spec-driven inference for the PPO20 v8 entity MLP."""

from collections import defaultdict

import torch
from torch import nn


ROW_FEATURES = {
    "shop": ("v8Shop", "equipShop"),
    "owned": ("v8Owned",),
    "rewards": ("v8Rewards", "equipReward"),
}
POINTERS = {
    "shop": "BUY",
    "owned": "SELL",
    "rewards": "REWARD",
    "personal": "PERSONAL",
    "cards": "CARD",
    "bands": "BAND",
    "upperItem": "UPPER_EQUIP",
    "upperTarget": "UPPER_TARGET",
}


def _layers(weights, prefix, *, output_relu):
    first = weights[f"{prefix}.0.weight"]
    last = weights[f"{prefix}.2.weight"]
    layers = [nn.Linear(first.shape[1], first.shape[0]), nn.ReLU(),
              nn.Linear(last.shape[1], last.shape[0])]
    if output_relu:
        layers.append(nn.ReLU())
    return nn.Sequential(*layers)


class PPO20Net(nn.Module):
    def __init__(self, spec, weights):
        super().__init__()
        self.spec = spec
        self.emb = nn.ModuleDict({
            name: nn.Embedding(count, weights[f"emb.{name}.weight"].shape[1])
            for name, count in spec["vocab"].items()
            if f"emb.{name}.weight" in weights
        })
        self.ids = defaultdict(list)
        for block, column, vocab in spec["ids"]:
            self.ids[block].append((column, vocab))
        # The checkpoint preserves module registration order, which is also the
        # order of the pooled features feeding the trunk.
        self.enc = nn.ModuleDict({
            key.split(".")[1]: _layers(weights, key.removesuffix(".0.weight"), output_relu=True)
            for key in weights if key.startswith("enc.") and key.endswith(".0.weight")
        })
        for name in self.enc:
            width = spec["blocks"][name]["width"]
            id_columns = {column for column, _ in self.ids[name]}
            self.register_buffer(
                f"num_{name}",
                torch.tensor([i for i in range(width) if i not in id_columns], dtype=torch.long),
                persistent=False,
            )
        self.bonds = _layers(weights, "bonds", output_relu=True)
        self.trunk = _layers(weights, "trunk", output_relu=True)
        self.value = _layers(weights, "value", output_relu=False)
        scalars, context = weights["scalar.weight"].shape
        self.scalar = nn.Linear(context, scalars)
        self.ptr = nn.ModuleDict({
            name: _layers(weights, f"ptr.{name}", output_relu=False)
            for name in sorted(POINTERS, key=lambda name: spec["act"][POINTERS[name]])
        })
        offset = scalars
        for name in self.ptr:
            if spec["act"][POINTERS[name]] != offset:
                raise ValueError(f"PPO20 action offset mismatch for {name}")
            offset += spec["blocks"][name]["count"]
        if offset != spec["actions"]:
            raise ValueError("PPO20 action count mismatch")
        self.load_state_dict(weights)

    def _rows(self, obs, name):
        block = self.spec["blocks"][name]
        offset, count, width = block["offset"], block["count"], block["width"]
        return obs[:, offset:offset + count * width].reshape(obs.shape[0], count, width)

    def forward(self, obs, mask=None):
        entities = {}
        pooled = []
        for name, encoder in self.enc.items():
            rows = self._rows(obs, name)
            features = [rows.index_select(2, getattr(self, f"num_{name}"))]
            for column, vocab in self.ids[name]:
                emb = self.emb[vocab]
                code = rows[..., column].round().long().clamp(0, emb.num_embeddings - 1)
                features.append(emb(code))
            features.extend(self._rows(obs, block) for block in ROW_FEATURES.get(name, ()))
            encoded = encoder(torch.cat(features, dim=-1))
            entities[name] = encoded
            if name != "global":
                present = rows[..., :1] > 0.5
                mean = (encoded * present).sum(1) / present.sum(1).clamp_min(1)
                maximum = encoded.masked_fill(~present, -1e4).amax(1)
                maximum = torch.where(present.any(1), maximum, 0)
                pooled.extend((mean, maximum))

        bonds = self.bonds(self._rows(obs, "bonds").flatten(1))
        context = self.trunk(torch.cat([entities["global"][:, 0], bonds, *pooled], dim=-1))
        logits = [self.scalar(context)]
        for name, pointer in self.ptr.items():
            rows = entities[name]
            expanded = context[:, None].expand(-1, rows.shape[1], -1)
            logits.append(pointer(torch.cat([rows, expanded], dim=-1)).squeeze(-1))
        logits = torch.cat(logits, dim=-1)
        if mask is not None:
            logits = logits.masked_fill(~mask, -1e9)
        return logits, self.value(context).squeeze(-1)
