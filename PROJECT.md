# Pramaan AI

## Problem statement

A student can define overfitting and still give a poor answer to a practical question.

> Your model scores 99% on its training data. Would you deploy it? What would you check first?

If the student says, “I’ll check training accuracy again,” a low score tells them very little. Did they miss the need for unseen examples? Do they know the concept but struggle to apply it? Could they explain their reasoning more clearly in Telugu than in English?

**The problem is how to identify the exact reasoning step a student missed, show them the evidence, and check whether they can apply that step in a new situation.** Technical understanding and English communication need separate feedback so the student knows what to practise next.

## About the project

Pramaan AI is a study and interview practice app for college students preparing for project vivas, campus placements and technical interviews. A student starts with their own notes, answers a question about a claim, then applies the same idea to a different problem. They can type throughout or opt into Telugu–English voice practice.

### How a session works

1. **Choose the evidence.** Paste notes or upload a PDF or image. Review the extracted text and verify the passage you want to practise.
2. **Defend a claim in MindCourt.** Answer a question and a follow-up. If you use voice, edit the transcript before confirming your answer.
3. **Review the assessment.** Compare your answer with the cited passage. Correct the answer, challenge the reasoning or accept the verdict. Only accepted, supported results can update your profile or create exercises. An unresolved objection stays unrated.
4. **Apply the idea in InterviewMitra.** Try a new scenario aimed at the missed step. Open **Why this question?** to trace the exercise back to your earlier answer and the supporting passage. An interview mistake can lead back to a focused MindCourt question.
5. **Check progress.** Compare attempts on the same skill. A stronger answer in a new situation can move the skill from *Needs practice* to *Improving*. A further independent success can earn *Demonstrated*. An English retry gives communication feedback separately.

## Try the same notes with two different answers

After [setting up the app](./README.md#steps-to-run-the-project), sign in and choose **My History → Simulated → New draft**. Use **Model evaluation** as the topic and **Machine learning engineer** as the target role. Paste these [sample notes](./fixtures/evaluation.json).

```text
High training accuracy can reflect overfitting. Evaluate generalization on independent labeled examples that the model has never seen. Use validation data to tune model choices. Repeated tuning on the final test set makes its estimate optimistic.
```

Try two fresh drafts with the same notes. In each draft, use one row’s answer for both MindCourt turns. Confirm each answer, inspect the evidence, accept the verdict and open the resulting interview exercise.

| Student answer | Missed reasoning step | Simulated interview exercise |
| --- | --- | --- |
| “I will check training accuracy again.” | Test on independent examples the model has never seen. | Evaluate a spam filter on new messages. |
| “I would tune the model on the final test set after every change.” | Tune on validation data and reserve the test set for final evaluation. | Compare recommendation models fairly. |

For the spam filter, a stronger answer would be “I’d label a fresh batch of messages the model never saw during training and measure its errors there. Training accuracy alone can hide memorisation.” This answer identifies both the missing test and why it matters.

These examples use scripted responses and fresh simulated history. Live questions can vary. The comparison of both cases has automated test coverage and still needs a full live check.

## What runs where

| Component | Responsibility |
| --- | --- |
| React, TypeScript and Vite | Practice screens, note review, microphone consent, playback and progress comparisons |
| Python and FastAPI | Account checks, answer confirmation, evidence validation, assessment rules and selection of the next exercise |
| Supabase Auth and PostgreSQL | Google sign-in, private practice history and the shared credit ledger |
| Sarvam 105B and optional Prism | Live question generation, assessment and an optional second check of ratings |
| Sarvam Document AI, Bulbul and Saaras | Optional document extraction, spoken prompts and transcription |

Simulated practice uses Google and Supabase but makes no Sarvam calls. Live features use the operator’s Sarvam account and can consume credits. See [setup and spending limits](./SETUP.md#enable-live-practice) and the [architecture](./ARCHITECTURE.md) for details.
