# Automatic Vinyl Click Repair

## Recommended approach

For fully automatic vinyl click repair without manual review, use a
hybrid signal-processing approach combining:

1.  Statistical click detection.
2.  Stereo-channel comparison.
3.  Auditory/perceptual analysis.
4.  Adaptive reconstruction using autoregressive (AR) prediction.
5.  Confidence-based processing with conservative fallback.

Do not use a neural network as the sole click detector, and do not
remove every transient that exceeds a fixed amplitude threshold. Vinyl
clicks and legitimate musical transients can look remarkably similar.
The system should prioritize minimizing audible false positives, even if
some clicks remain.

## 1. Detection architecture

A practical offline restoration pipeline:

1.  **Input:** Preserve an untouched, lossless copy of the original
    stereo transfer.
2.  **Candidate detection:** Use prediction-error detection, amplitude
    and derivative analysis, and spectral outlier detection.
3.  **Candidate classification:** Examine left/right channel
    relationships, temporal characteristics, frequency distribution, and
    musical-transient evidence.
4.  **Confidence estimation:** Estimate how likely each candidate is to
    be a genuine defect.
5.  **Reconstruction:** Use AR prediction, interpolation, or
    stereo-assisted reconstruction.
6.  **Output:** Produce a restored file and retain a record of what was
    changed.

### Confidence-based decisions

  -----------------------------------------------------------------------
  Confidence                          Recommended action
  ----------------------------------- -----------------------------------
  High                                Repair

  Medium                              Apply conservative repair only when
                                      the expected benefit is clear

  Low                                 Preserve the original
  -----------------------------------------------------------------------

The confidence score should be calibrated against real recordings and
listening tests. It should not be treated as a probability until it has
been validated as one.

## 2. Detection methods

### A. Autoregressive prediction-error detection

**Recommended primary detector.**

An autoregressive model predicts audio samples from preceding samples:

\[ x\[n\] = `\sum`{=tex}\_{k=1}\^{p} a_k x\[n-k\] + e\[n\] \]

Where:

-   (x\[n\]) is the audio signal.
-   (a_k) are the prediction coefficients.
-   \(p\) is the model order.
-   (e\[n\]) is the prediction error.

A click can produce an unusually large prediction error. A detector can:

1.  Estimate local audio characteristics.
2.  Predict upcoming samples.
3.  Calculate prediction errors.
4.  Detect outliers using an adaptive threshold.
5.  Group adjacent outliers into candidate events.
6.  Pass candidates to further classification.

**Advantages** - Computationally inexpensive. - Does not require
training data. - Suitable for short disturbances. - Can be combined with
bidirectional processing.

**Limitations** - Legitimate musical transients can also produce large
prediction errors. - Model order, analysis-window length, and thresholds
affect performance. - A simple one-sided detector can struggle around
abrupt musical changes.

Use adaptive thresholds based on local signal statistics rather than a
single global threshold.

### B. Bidirectional prediction

**Strongly recommended for offline restoration.**

A forward-only detector asks whether a sample is consistent with what
came before it. Bidirectional processing also examines the signal from
the opposite direction.

-   Forward prediction: does the event fit the preceding audio?
-   Backward prediction: does it fit the following audio?

Combining both directions can improve click localization and reduce
false detections. A real musical attack may be unusual relative to the
preceding samples but still fit the structure of the following signal.
An isolated click is often inconsistent in both directions.

Because The Ripper can process files offline, it does not need to
sacrifice future context for real-time operation.

### C. Stereo-channel analysis

**Important for stereo vinyl transfers.**

A record's two channels are encoded through different groove-wall
movements. A physical defect may therefore affect the channels
differently.

Analyse:

-   The left channel independently.
-   The right channel independently.
-   The relationship between the channels.

If a transient appears strongly in one channel but not the other, that
is useful evidence of a defect. However, it is not proof: legitimate
instruments, panning, phase differences, and stereo effects can also
produce channel-specific transients.

Prefer joint stereo or vector autoregressive modelling over simple
left/right amplitude comparison. The other channel can sometimes provide
useful information when reconstructing a damaged section.

This method is not equally useful for every recording. Mono-compatible
transfers, worn records, cartridge characteristics, and defects
affecting both groove walls can reduce its benefit.

### D. Auditory-model-based detection

**Recommended as an additional validation stage.**

Instead of asking only whether a waveform looks abnormal, estimate
whether the disturbance is perceptually audible.

Auditory models can account for: - Frequency-dependent hearing
sensitivity. - Masking by surrounding music. - Perceptual prominence of
transient noise. - Frequency and temporal characteristics.

An ERBlet or other auditory-inspired analysis can help distinguish a
measurable waveform anomaly from an audible defect. Use perceptual
analysis to inform whether a candidate warrants repair; it need not be
the sole detector.

## 3. Reconstruction methods

Detection and reconstruction are separate problems. Once a region is
classified as damaged, the system must estimate the missing original
audio.

  -----------------------------------------------------------------------
  Method                  Best application        Main compromise
  ----------------------- ----------------------- -----------------------
  Linear interpolation    Extremely short clicks  Can soften
                                                  high-frequency detail

  Cubic interpolation     Short, smooth           Can overshoot or create
                          disturbances            artifacts

  Autoregressive          More complex musical    Can invent or
  reconstruction          material                misrepresent local
                                                  detail
  -----------------------------------------------------------------------

### Recommended method: bidirectional AR interpolation

Estimate the missing section using samples on both sides of the damaged
region. In simplified form:

\[ `\hat{x}`{=tex}\[n\] = f(x\[n-M\], `\ldots`{=tex}, x\[n-1\],
x\[n+1\], `\ldots`{=tex}, x\[n+M\]) \]

Here, (f) represents the reconstruction model and (M) is the context
length.

This is generally more suitable than drawing a straight line between the
endpoints because musical waveforms are not usually linear over the
damaged interval.

For longer scratches, AR reconstruction becomes less reliable: the
longer the missing interval, the less information is available to infer
the original signal. Use conservative handling for long or overlapping
defects rather than assuming they can be perfectly reconstructed.

## 4. Trade-offs and failure modes

There are two main types of classification error.

### False positive

A legitimate musical transient is incorrectly classified as a click and
removed.

Examples: - Snare drum attacks. - Guitar pick attacks. - Piano hammer
strikes. - Castanets and percussion.

**Consequence:** The system permanently alters musical content.

### False negative

A genuine click is not detected and remains in the recording.

Examples: - Quiet clicks. - Clicks masked by loud music. - Wide or
irregular scratches.

**Consequence:** Some unwanted noise remains.

For archival restoration, favour false negatives over false positives.
It is generally better to leave a few clicks than to remove legitimate
musical information.

### Recommended compromises

  Decision               Recommendation
  ---------------------- -----------------------------------------------
  Detection threshold    Conservative and adaptive
  Click duration         Allow variable-length detection
  Stereo processing      Joint analysis, not simple channel comparison
  Reconstruction         Bidirectional AR
  Uncertain detections   Preserve original
  Overlapping clicks     Treat as a single damaged region
  Long scratches         Conservative reconstruction
  Perceptual masking     Avoid unnecessary repair of inaudible defects
  Processing mode        Offline, non-destructive

## 5. User-facing restoration profiles

Keep the interface simple. Expose a few understandable profiles while
retaining more detailed DSP controls internally.

### Conservative --- default

-   Requires high detection confidence.
-   Repairs obvious clicks.
-   Prioritizes preservation of musical content.
-   Leaves ambiguous transients untouched.

### Balanced

-   Uses a moderately lower detection threshold.
-   Removes more clicks and crackle.
-   Uses stereo-assisted reconstruction.
-   Accepts a somewhat higher false-positive risk.

### Aggressive

-   Uses a lower detection threshold.
-   Attempts to remove quieter and less obvious defects.
-   Performs more extensive reconstruction.
-   Has a greater risk of modifying musical transients.

For automatic album processing, Conservative should be the default.

## 6. Evaluation and testing

Before selecting thresholds or profiles, evaluate the algorithms using
three kinds of material.

### A. Clean music with artificially introduced clicks

Start with clean recordings and introduce click waveforms extracted from
damaged records. This provides ground truth: the damaged samples and
their locations are known.

Use this dataset to measure detection and reconstruction performance.

### B. Real vinyl recordings

Test on actual transfers containing scratches, crackle, clicks, and
other surface defects. This checks whether the algorithms generalize
beyond artificially generated disturbances.

### C. Difficult musical material

Include: - Jazz with brushes and cymbals. - Classical music with sharp
piano attacks. - Acoustic guitar. - Percussion-heavy music. - Quiet
passages. - Dense orchestral music.

These examples are useful for finding false positives.

### Metrics to track

  -----------------------------------------------------------------------
  Metric                              What it measures
  ----------------------------------- -----------------------------------
  Precision                           Of the detected events, how many
                                      were genuine clicks?

  Recall                              How many genuine clicks were
                                      detected?

  False-positive rate                 How often was musical content
                                      incorrectly flagged?

  SNR improvement                     How much noise was removed relative
                                      to the reference?

  Segmental SNR                       How well the signal was
                                      reconstructed locally

  Listening tests                     Whether the result actually sounds
                                      better
  -----------------------------------------------------------------------

Emphasize precision and listening tests rather than maximizing recall. A
high recall score is not useful if the system damages musical
transients.

A useful research resource is the CTU click-detection research project,
which provides implementations, test recordings, and comparisons against
human listening-test results.

## 7. Recommended implementation for The Ripper

  Component               Recommended approach
  ----------------------- -----------------------------------
  Primary detector        Adaptive AR prediction error
  Secondary detector      Bidirectional prediction
  Stereo analysis         Vector autoregressive modelling
  Perceptual validation   ERBlet or auditory-model analysis
  Click reconstruction    Bidirectional AR interpolation
  Short-click fallback    Cubic interpolation
  Long-scratch handling   Conservative reconstruction
  Safety mechanism        Confidence-based preservation

Start with classical DSP rather than training a neural network.
Classical methods are easier to inspect, tune, benchmark, and reproduce.
A neural network can be added later as an additional detection or
classification stage.

### Difference-signal auditing

Save a difference signal alongside the restored recording:

\[ D(t) = Original(t) - Restored(t) \]

This allows the user to listen to exactly what the algorithm removed. It
is useful for detecting accidental removal of musical content and
auditing restoration quality, even when the processing itself is fully
automatic.

Keep the original recording untouched. Restoration should create a new
output rather than overwrite the archival transfer.

## 8. Priority research papers

These are useful starting points for implementing the proposed
architecture:

1.  **Elimination of Impulsive Disturbances From Archive Audio Signals
    Using Bidirectional Processing (2013).** Investigates forward and
    backward processing for improved impulsive-disturbance localization.
    This is a strong foundation for the detection architecture.
2.  **Performance Evaluation of Perceptible Impulsive Noise Detection
    Methods Based on Auditory Models (2025).** Evaluates
    auditory-model-based approaches to distinguishing perceptible clicks
    from other waveform anomalies.
3.  **Localization of Impulsive Disturbances in Audio Signals Using
    Template Matching (2015).** Investigates template matching for
    locating impulsive disturbances.
4.  **Comparison of Autoregressive Model Based Perceptible Click
    Detection Algorithms (2022).** Compares AR-based detection methods
    and their performance.
5.  **Detection of Clicks in Analog Records Using Peripheral-Ear Model
    (2016).** Investigates auditory-model-based click detection for
    analogue records.
6.  **Elimination of Clicks and Background Noise from Archive Gramophone
    Recordings Using the Two Track Mono Approach (1996).** Explores the
    use of two playback channels to reduce defects in mono recordings.

## Final design principle

**Detect aggressively, classify conservatively, reconstruct
selectively.**

This balances automatic operation with preservation of the original
musical information. No fully automatic method can perfectly distinguish
every click from every legitimate transient, so the system should be
designed to avoid destructive repairs when the evidence is uncertain.

---

## Implementation status in The Ripper (15 Dec 2026)

Built from this document: `src/ripper/analysis/clicks.py` (DSP), `src/ripper/storage/restore.py`
(files, verification, report), `src/ripper/ui/restoredialog.py` (Review page, "Repair clicks…").

| Section | Status |
| --- | --- |
| 1-2A/B. Bidirectional AR prediction-error detection, adaptive (robust local) threshold | Built |
| 2C. Stereo analysis | Partly: the other channel and the phase of the residuals adjust the confidence. No vector AR |
| 2D. Auditory model | Simplified stand-in only: ERB-spaced bands, spreading, a fixed offset and Terhardt's threshold in quiet. It is not an ERBlet and has not been checked against listening tests |
| 3. Reconstruction | Bidirectional least-squares AR interpolation; cubic for 1-2 sample clicks and as a fallback; no stereo-assisted reconstruction yet |
| 4-5. Profiles, confidence tiers | Built (Conservative default). Medium confidence repairs only the detected samples, and only when clearly audible |
| 6. Evaluation | Synthetic clicks on synthetic music, plus one listening check on 45 s of real vinyl (18 Dec 2026: a quiet passage, a cymbal and cowbell passage, one more). The owner heard only clicks and crackle in the Conservative and Aggressive difference files; no cymbal or cowbell bled through in any profile. One record, one listener, no measured ground truth, so thresholds are still starting points |
| 7. Difference signal, non-destructive output | Built: `restored-*.wav`, `restored-*-difference.flac`, `restore-*.json`; the master is never opened for writing; every sample outside a reported repair is checked bit-identical |
| Neural network | Not started, as recommended |

Known limits: each candidate is re-judged on 2048 samples either side of it, so verdicts mostly do not depend on where the analysis blocks fall (on the 45 s real clip about 95% of repairs agree when the same audio starts at a different point, up from about 80% with block-wide models). Borderline events can still flip. Aggressive runs at about real time on a laptop-class CPU; Conservative about six times faster.

Also: a quiet, ringing click tail that the AR model can predict is not detected, so only
the sharp part of such a click is repaired. Events wider than the profile allows (2, 4 or 8 ms)
are left alone and listed. Clicks and thresholds have not been calibrated for 78 rpm or tape.

### Other restoration modules (18 Dec 2026)

Not part of the click-repair paper, added alongside it as stages 2 and 3 of the chain in
`storage/stages.py`: `analysis/filters.py` (rumble high-pass and hum notches, one linear-phase
filter; hum is detected from the long-term spectrum and only filtered if a line stands out by 6 dB
or more in at least 90% of 3-second frames) and `analysis/hiss.py` (spectral subtraction, noise
floor from the 10th percentile of each frequency's level). Tested on synthetic defects; on the
45 s real clip the hum scan found nothing to filter and hiss reduction lowered the quietest tenth
by about 5, 7 and 8 dB (light, medium, strong) while the loudest tenth changed by 0.01 dB.
Hiss reduction here is generic broadband noise reduction, not Dolby decoding.

### Live playback (19 Dec 2026)

`engine/dsp.py` runs stages 1-3 ahead of the play position and crossfades between the original
and the processed audio. Each stage on its own equals the offline result to float precision away
from the first and last second of a file (click repair even at the ends). With all stages on,
live and offline differ by up to about 0.1% of full scale, because the offline stages measure
hum and the noise floor on the previous stage's output and the live chain measures them on the
original file. Measured on this sandbox: all four modules together run at about 4.6 times real
time. Aggressive click repair is not offered live.
