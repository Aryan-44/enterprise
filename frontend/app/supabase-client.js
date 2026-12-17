import { createClient } from "@supabase/supabase-js";

// Both values are public by design: the publishable key only allows what the
// Supabase project's own rules allow, and sign-in still needs a valid password.
const url = process.env.NEXT_PUBLIC_SUPABASE_URL;
const publishableKey = process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY;

export const supabase = url && publishableKey ? createClient(url, publishableKey) : null;
