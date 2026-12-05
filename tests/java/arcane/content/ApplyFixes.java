package arcane.content;

import java.nio.file.Files;
import java.nio.file.Paths;

/** Test harness: java arcane.content.ApplyFixes GAMEDATA LIST OUT (prints "error: ..." when the list does not apply). */
public final class ApplyFixes {
    public static void main(String[] args) throws Exception {
        byte[] gamedata = Files.readAllBytes(Paths.get(args[0]));
        try {
            Files.write(Paths.get(args[2]), ScriptFixes.applyOrThrow(gamedata, Files.readAllBytes(Paths.get(args[1]))));
            System.out.println("ok");
        } catch (IllegalArgumentException e) {
            Files.write(Paths.get(args[2]), ScriptFixes.apply(gamedata, Files.readAllBytes(Paths.get(args[1]))));
            System.out.println("error: " + e.getMessage());
        }
    }
}
