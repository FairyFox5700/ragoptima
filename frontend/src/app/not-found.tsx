import Link from "next/link";

export default function NotFound() {
  return (
    <div className="max-w-xl">
      <h1 className="text-2xl font-semibold">Page not found</h1>
      <p className="mt-2 text-muted-foreground">This screen does not exist. Use the navigation, or go back to the overview.</p>
      <Link href="/" className="mt-4 inline-flex min-h-11 items-center font-medium text-primary underline underline-offset-4">
        Back to Overview
      </Link>
    </div>
  );
}
