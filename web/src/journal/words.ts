// Body parts are saved in lower case: on screen they start with a capital.
export const sentenceCase = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
