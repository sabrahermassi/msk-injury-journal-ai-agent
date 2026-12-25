# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Everyone who has an account, the owner included, tracking their own muscle and sports injuries. They write short notes about pain, activity and what helped, sometimes on a phone, and come back later to find things or to prepare a doctor visit.

## Product Purpose

A journal for injury records with an AI agent over it. The main job is asking a question and getting an answer that can be trusted: every claim comes from the user's saved notes or PDFs, with its source. When they don't say, the agent says it could not find that.

## Positioning

Answers carry citations checked word for word against the user's own notes and PDFs, the agent refuses instead of guessing, and nothing is saved or changed without the user's approval.

## Operating Context

- Pages: Your progress, New entry, Search your journal, Ask your journal, Doctor summary.
- New entry saves a note or a medical PDF; the fields read from it can be corrected.
- The doctor summary is printed or saved as PDF for a visit.
- Settings: your email, log out and delete your account.
- The app runs on local models and Postgres on the owner's machine.

## Capabilities and Constraints

- The product is an "agent", never an "assistant".
- No medical advice, diagnosis or judging of lab values. An emergency check runs before any model.
- Notes are health data. Each user sees only their own.
- Only free tools: no paid hosting or services.
- Open: whether the app will be hosted.

## Brand Commitments

- Name: MSK Injury Journal.
- Copy is plain and calm, and a refusal says why and what to try next.

## Evidence on Hand

- Made-up notes for demos and evals. Real notes are never used in design work, screenshots or git.
- Measured agent results: `docs/agent/slo-performance.md`.
- No testimonials, customers or pricing exist; don't invent any.

## Product Principles

1. A source for every claim, or say it was not found.
2. Safety before cleverness.
3. The user confirms every change.
4. Never show a control with nothing behind it.

## Accessibility & Inclusion

WCAG 2.2 AA, with one exception the owner chose: field and button outlines are pale.
