import os
import shutil
import difflib

def get_similar_groups(files, threshold):
    groups = []
    while files:
        base_file = files.pop(0)
        similar_files = [base_file]

        for other_file in files[:]:
            similarity = difflib.SequenceMatcher(None, base_file, other_file).ratio()
            if similarity >= threshold:
                similar_files.append(other_file)
                files.remove(other_file)

        groups.append(similar_files)
    return groups

def organize_files(base_dir, threshold, demo=False):
    all_files = []
    
    # Collect all files from subdirectories
    for root, _, files in os.walk(base_dir):
        for file in files:
            all_files.append(os.path.join(root, file))
    
    file_names = [os.path.basename(f) for f in all_files]
    
    groups = get_similar_groups(file_names, threshold)
    
    for group in groups:
        common_prefix = os.path.commonprefix(group).strip().replace(" ", "_") or "Unsorted"
        target_dir = os.path.join(base_dir, common_prefix)
        
        if demo:
            print(f"Would create directory: {target_dir}")
            for file in group:
                print(f"Would move: {file} to {target_dir}")
        else:
            os.makedirs(target_dir, exist_ok=True)
            for file in group:
                src_path = next(f for f in all_files if os.path.basename(f) == file)
                shutil.move(src_path, target_dir)
            print(f"Moved {len(group)} files to {target_dir}")

if __name__ == "__main__":
    base_directory = input("Enter the base directory to organize: ")
    similarity_threshold = float(input("Enter similarity threshold (0-1, e.g., 0.85): "))
    mode = input("Enter mode (demo/move): ").strip().lower()

    organize_files(base_directory, similarity_threshold, demo=(mode == "demo"))
