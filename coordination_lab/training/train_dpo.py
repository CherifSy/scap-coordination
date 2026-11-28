"""Layer-2 LoRA/DPO fine-tuning script for training coordination-aware open-weights models.

Consumes SCAP's exported `dpo_pairs.jsonl` (produced by `TrajectoryLogger.export_dpo_pairs`)
and formats clean `(prompt, chosen, rejected)` preference records for Hugging Face TRL `DPOTrainer`.

Usage:
    # Validate and preview formatted DPO dataset locally (ZERO GPU / ZERO extra deps needed):
    python -m coordination_lab.training.train_dpo --dataset results/dpo_pairs.jsonl --dry-run

    # Launch real LoRA + DPO training on a cloud GPU (requires torch, transformers, peft, trl, datasets):
    python -m coordination_lab.training.train_dpo \
        --dataset results/dpo_pairs.jsonl \
        --base-model Qwen/Qwen2.5-Coder-7B-Instruct \
        --output-dir checkpoints/scap-dpo-7b \
        --epochs 2
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any


def format_dpo_record(raw: dict[str, Any]) -> dict[str, str]:
    """Convert a raw SCAP trajectory preference pair into standard TRL DPO text columns."""
    prompt_obj = raw.get("prompt", {})
    chosen_obj = raw.get("chosen", {})
    rejected_obj = raw.get("rejected", {})

    prompt_text = (
        "You are a software engineering agent coordinating inside a shared SCAP workspace.\n"
        f"Agent Role: {prompt_obj.get('agent_id', 'worker')}\n"
        f"Boundary Context: {prompt_obj.get('context', raw.get('contract_id', 'unknown'))}\n"
        f"Prior Failure Mode to Avoid: {prompt_obj.get('prior_failure_type', 'conflict')}\n"
        "Emit the next valid SCAP protocol action as JSON."
    )
    chosen_text = json.dumps(
        {
            "action": chosen_obj.get("action"),
            "outcome": chosen_obj.get("outcome"),
            "payload": chosen_obj.get("payload", {}),
        },
        sort_keys=True,
    )
    rejected_text = json.dumps(
        {
            "action": rejected_obj.get("action"),
            "outcome": rejected_obj.get("outcome"),
            "payload": rejected_obj.get("payload", {}),
        },
        sort_keys=True,
    )
    return {"prompt": prompt_text, "chosen": chosen_text, "rejected": rejected_text}


def load_and_validate_dpo_dataset(path: str | Path) -> list[dict[str, str]]:
    src = Path(path)
    if not src.exists():
        raise FileNotFoundError(f"DPO dataset not found: {src}")
    records: list[dict[str, str]] = []
    for line_no, raw_line in enumerate(src.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        parsed = json.loads(line)
        rec = format_dpo_record(parsed)
        if rec["chosen"] == rec["rejected"]:
            raise ValueError(f"Line {line_no}: chosen and rejected payloads are identical.")
        records.append(rec)
    if not records:
        raise ValueError(f"DPO dataset '{src}' contains 0 valid preference pairs.")
    return records


def run_trl_lora_dpo(
    records: list[dict[str, str]],
    base_model: str,
    output_dir: str,
    epochs: int,
    learning_rate: float,
    lora_r: int,
) -> None:
    """Execute real LoRA + DPO training when GPU ML stack (trl/peft/transformers/datasets) is installed."""
    try:
        from datasets import Dataset  # type: ignore[import-not-found]
        from peft import LoraConfig  # type: ignore[import-not-found]
        from transformers import AutoModelForCausalLM, AutoTokenizer  # type: ignore[import-not-found]
        from trl import DPOConfig, DPOTrainer  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            f"Missing GPU training dependency ({exc}). Install with: "
            "pip install torch transformers peft trl datasets accelerate"
        ) from exc

    ds = Dataset.from_list(records)
    tokenizer = AutoTokenizer.from_pretrained(base_model)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    model = AutoModelForCausalLM.from_pretrained(base_model, device_map="auto")
    peft_cfg = LoraConfig(
        r=lora_r,
        lora_alpha=lora_r * 2,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj"],
    )
    dpo_cfg = DPOConfig(
        output_dir=output_dir,
        num_train_epochs=epochs,
        per_device_train_batch_size=2,
        gradient_accumulation_steps=4,
        learning_rate=learning_rate,
        beta=0.1,
        logging_steps=5,
        save_strategy="epoch",
        bf16=True,
    )
    trainer = DPOTrainer(
        model=model,
        args=dpo_cfg,
        train_dataset=ds,
        processing_class=tokenizer,
        peft_config=peft_cfg,
    )
    trainer.train()
    trainer.save_model(output_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Train a coordination-aware open-weights model via LoRA + DPO")
    parser.add_argument("--dataset", required=True, help="Path to SCAP dpo_pairs.jsonl")
    parser.add_argument("--base-model", default="Qwen/Qwen2.5-Coder-7B-Instruct")
    parser.add_argument("--output-dir", default="checkpoints/scap-dpo")
    parser.add_argument("--epochs", type=int, default=2)
    parser.add_argument("--lr", type=float, default=5e-5)
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--dry-run", action="store_true", help="Validate & preview dataset without GPU training")
    args = parser.parse_args(argv)

    records = load_and_validate_dpo_dataset(args.dataset)
    if args.dry_run:
        print(
            json.dumps(
                {
                    "ok": True,
                    "mode": "dry_run",
                    "valid_pairs": len(records),
                    "base_model": args.base_model,
                    "sample_pair": records[0],
                },
                indent=2,
            )
        )
        return 0

    run_trl_lora_dpo(records, args.base_model, args.output_dir, args.epochs, args.lr, args.lora_r)
    print(json.dumps({"ok": True, "trained_pairs": len(records), "output_dir": args.output_dir}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
