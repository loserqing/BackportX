import java.nio.file.*;
import java.util.*;
import org.refactoringminer.api.*;
import org.refactoringminer.rm1.GitHistoryRefactoringMinerImpl;

/** Compare only snapshots supplied by the caller. No repository or commit access. */
public class Moves {
    public static void main(String[] args) {
        new GitHistoryRefactoringMinerImpl().detectAtDirectories(Path.of(args[0]), Path.of(args[1]),
            new RefactoringHandler() {
                @Override public void handleException(String id, Exception ex) {
                    throw new IllegalStateException("RefactoringMiner failed", ex);
                }
                @Override public void handle(String id, List<Refactoring> refs) {
                    for (var ref : refs) {
                        var before = ref.getInvolvedClassesBeforeRefactoring();
                        var after = ref.getInvolvedClassesAfterRefactoring();
                        if (before.size()!=1 || after.size()!=1) continue;
                        var a = before.iterator().next();
                        var b = after.iterator().next();
                        if (a.equals(b)) continue;
                        System.out.println(String.join("\t", "MOVE", ref.getRefactoringType().name(),
                            a.getLeft(), a.getRight(), b.getLeft(), b.getRight()));
                    }
                    System.out.println("DONE");
                }
            });
    }
}
