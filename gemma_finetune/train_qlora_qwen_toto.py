"""Qwen3 1.7Bをtoto 1X2専用分類器としてQLoRA微調整する。"""

from __future__ import annotations

import argparse
import os

from unsloth import FastLanguageModel
from unsloth.chat_templates import get_chat_template, train_on_responses_only
from datasets import load_dataset
from trl import SFTConfig, SFTTrainer


BASE = "unsloth/Qwen3-1.7B"
MAX_SEQ = 1024
CHAT_TEMPLATE = "qwen3-instruct"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DATA = os.path.join(HERE, "..", "toto", "qwen_data", "train_2018_2023.jsonl")
DEFAULT_OUT = os.path.join(HERE, "outputs_qwen_toto")
DEFAULT_ADAPTER = os.path.join(HERE, "lora_toto_qwen")

SYSTEM = (
    "あなたはサッカーtotoの1X2分類器です。入力は試合前に確定した統計だけです。"
    "ホーム勝はH、引分はD、アウェイ勝はAとして、説明やMarkdownを付けず"
    "必ず{\"pick\":\"H|D|A\"}のJSONだけを返してください。"
)
INSTRUCTION = "次の試合前データから90分終了時のH/D/Aを1つ予測してください。\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", default=DEFAULT_DATA)
    parser.add_argument("--epochs", type=float, default=2.0)
    parser.add_argument("--lr", type=float, default=2e-4)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--gradient-accumulation", type=int, default=1)
    parser.add_argument("--out", default=DEFAULT_OUT)
    parser.add_argument("--adapter", default=DEFAULT_ADAPTER)
    args = parser.parse_args()

    print("=== toto専用 Qwen3 1.7B QLoRA 開始 ===", flush=True)
    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=BASE, max_seq_length=MAX_SEQ, load_in_4bit=True
    )
    tokenizer = get_chat_template(tokenizer, chat_template=CHAT_TEMPLATE)
    model = FastLanguageModel.get_peft_model(
        model,
        r=16,
        lora_alpha=16,
        lora_dropout=0.0,
        target_modules=[
            "q_proj", "k_proj", "v_proj", "o_proj",
            "gate_proj", "up_proj", "down_proj",
        ],
        use_gradient_checkpointing="unsloth",
        random_state=42,
    )

    def format_row(example):
        messages = [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": INSTRUCTION + example["instruction"]},
            {"role": "assistant", "content": example["output"]},
        ]
        return {"text": tokenizer.apply_chat_template(messages, tokenize=False)}

    dataset = load_dataset("json", data_files=args.data, split="train").map(format_row)
    print(f"学習データ: {len(dataset)}件", flush=True)
    config = SFTConfig(
        dataset_text_field="text",
        per_device_train_batch_size=args.batch_size,
        gradient_accumulation_steps=args.gradient_accumulation,
        warmup_steps=20,
        num_train_epochs=args.epochs,
        learning_rate=args.lr,
        logging_steps=10,
        optim="adamw_8bit",
        weight_decay=0.01,
        lr_scheduler_type="linear",
        seed=42,
        output_dir=args.out,
        report_to="none",
    )
    trainer = SFTTrainer(
        model=model, processing_class=tokenizer, train_dataset=dataset, args=config
    )
    trainer = train_on_responses_only(
        trainer,
        instruction_part="<|im_start|>user\n",
        response_part="<|im_start|>assistant\n",
    )
    stats = trainer.train()
    print(f"学習完了: train loss={stats.training_loss:.4f}", flush=True)
    model.save_pretrained(args.adapter)
    tokenizer.save_pretrained(args.adapter)
    print(f"LoRAアダプタ保存: {args.adapter}", flush=True)


if __name__ == "__main__":
    main()

