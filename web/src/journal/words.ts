// Body parts are saved in lower case: on screen they start with a capital.
export const sentenceCase = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

// The colour class for a pain level the user gave, 1 to 10. It only groups their number: the number is always shown too.
export const painClass = (severity: number) => (severity <= 3 ? "pain-low" : severity <= 6 ? "pain-mid" : "pain-high");
