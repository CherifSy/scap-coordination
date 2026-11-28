# Layer-2 Open-Model Training Guide (LoRA + DPO)

This guide walks through turning SCAP's logged coordination conflicts into a fine-tuned open-weights coding model (e.g., `Qwen/Qwen2.5-Coder-7B-Instruct` or `Llama-3.1-8B-Instruct`).

## Step 1: Collect Real + Benchmark Coordination Preference Pairs ($0)
```bash
# Generate starter DPO pairs from CoupledBench-Mini:
python -m coordination_lab.bench.evaluate --trials 50 --seed 42 --out-dir results

# Or export pairs from a live multi-agent session DB:
scap --db .scap/state.db export-dpo --out results/live_dpo_pairs.jsonl
```

## Step 2: Validate Dataset Locally ($0, No GPU Needed)
```bash
python -m coordination_lab.training.train_dpo --dataset results/dpo_pairs.jsonl --dry-run
```

## Step 3: Fine-Tune on 1 Cloud GPU (~$3–$15 on a single A100/H100 for 1–2 hours)
```bash
pip install torch transformers peft trl datasets accelerate

python -m coordination_lab.training.train_dpo \
  --dataset results/dpo_pairs.jsonl \
  --base-model Qwen/Qwen2.5-Coder-7B-Instruct \
  --output-dir checkpoints/scap-dpo-7b \
  --epochs 2
```

## Step 4: Evaluate Before vs. After
Run the base model vs. `checkpoints/scap-dpo-7b` on `scap-live-bench` (pointing `OPENAI_BASE_URL` at your local vLLM / SGLang server) and compare:
1. Protocol compliance rate (remembering leases & verified facts without prompt reminders)
2. Silent conflict rate
3. Sycophancy propagation rate
